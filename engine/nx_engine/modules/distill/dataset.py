"""Makes an ordinary dataset version from the answers that are left and the rows of experts.

It goes in parts, because a check of `datasets` runs in between and a job may not wait for it:

1. fill a draft with the answers and the expert rows,
2. let `datasets` compare the rows with the passages that they cite,
3. note which answers no passage supports, and freeze the version.

Each part looks at what is there first, so it can happen again after a crash.

For on-policy distillation the rows are only questions, because the student writes the answers
itself. There is nothing to reject and nothing to compare then.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from itertools import batched, product
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from nx_engine.contracts.datasets import (
    Datasets,
    DatasetsError,
    DatasetVersion,
    NewRow,
    RowKind,
    RowOrigin,
    RowPurpose,
    Split,
    SupportCounts,
    TeacherRecord,
    VersionNotFoundError,
    VersionState,
)
from nx_engine.contracts.datasets import Message as RowMessage
from nx_engine.contracts.distill import (
    QUESTION_ROWS,
    DistilSpec,
    ExpertRows,
    load_distil_file,
)
from nx_engine.core import registry

from .answers import Answers
from .contradictions import Said, contradictions
from .experts import as_new_row, rows_of
from .filters import WhyRejected
from .models import AnswerRow, RunRow
from .prompts import Prompt, choose
from .sets import PromptSets, as_row_messages
from .several import TeacherOfRun, changed, working
from .teacher import Stopped, many_rejected

if TYPE_CHECKING:
    from .service import DistillService

VALIDATION_SHARE = 0.05
MOST_VALIDATION = 200
FEWEST_FOR_VALIDATION = 20
"""5 % of the prompts, at most 200, show during the training when the student begins to learn by
heart. With fewer than 20 prompts there are none (all proposed)."""

_AT_ONCE = 1000

CHECK_STOPPED = "check_stopped"
NOTHING_LEFT = "nothing_left"


class StoppedEarlyError(Exception):
    """Somebody stopped the job in the middle. The next one starts this part again."""


class RowsAdded(BaseModel):
    """What went into the draft, in this order: the rows of the teacher, then those of experts."""

    model_config = ConfigDict(frozen=True)

    teacher_rows: int
    expert_rows: int
    """Without their repetitions."""
    expert_copies: int
    """How many rows of the version these are, with the weight."""
    experts_in_test_data: int
    """Expert rows that were left out, because a test set asks the same."""
    validation_rows: int
    experts_not_supported: int = 0
    """Expert rows that the check of `datasets` left out."""
    check_run_id: str | None = None
    """The run of `datasets` that compares the rows with their passages."""
    questions: int = 0
    """Rows without an answer, for on-policy distillation."""
    questions_in_test_data: int = 0
    """Questions that were left out, because a test set asks the same."""
    contradictions: int = 0
    """Pairs of answers from two teachers that do not go together. The first ones are listed."""

    def plus(self, other: RowsAdded) -> RowsAdded:
        """Both hold only questions."""
        return self.model_copy(
            update={
                name: getattr(self, name) + getattr(other, name)
                for name in ("validation_rows", "questions", "questions_in_test_data")
            }
        )


@dataclass(frozen=True, slots=True)
class Frozen:
    version_id: str
    digest: str


def answer_text(row: AnswerRow, *, keep_reasoning: bool) -> str:
    """What the student learns to write. The marks are those of the usual open models, whose
    templates know them."""
    if keep_reasoning and row.reasoning and row.reasoning.strip():
        return f"<think>\n{row.reasoning.strip()}\n</think>\n\n{row.text.strip()}"
    return row.text.strip()


class Assembly:
    def __init__(
        self,
        prompts: PromptSets,
        answers: Answers,
        service: DistillService,
    ) -> None:
        self.prompts = prompts
        self.answers = answers
        self._service = service

    def next_part(
        self,
        run_id: str,
        *,
        check_again: bool = False,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Frozen | Stopped | None:
        """Do what comes next. None means that the check of `datasets` is under way."""
        row = self._service.row(run_id)
        spec = load_distil_file(row.run_file)
        datasets = registry.get(Datasets)
        try:
            draft = self._draft(row)
            if draft is not None and draft.state is VersionState.FROZEN:
                assert draft.digest is not None
                return Frozen(draft.id, draft.digest)
            if spec.distillation.is_on_policy:
                return self._only_questions(row, spec, draft, should_stop)
            if draft is None or row.rows_added is None:
                self._count_what_nobody_asked(row, spec)
                if self.answers.counts(row.id).kept == 0:
                    return _nothing_left()
                draft, added = self._fill(row, spec, draft, should_stop)
            else:
                added = RowsAdded.model_validate(row.rows_added)
            found = datasets.support_result(draft.id)
            if found.waiting and not found.is_running:
                if added.check_run_id is not None and not check_again:
                    return _check_stopped(found)
                check = datasets.start_support_check(
                    draft.id, model_id=spec.distillation.checks.judge_id
                )
                added = self._keep(row.id, added.model_copy(update={"check_run_id": check}))
                found = datasets.support_result(draft.id)
            if found.is_running:
                return None
            if found.waiting:
                return _check_stopped(found)
            self._take_results(row.id, draft.id, added)
            counts = self.answers.counts(row.id)
            if counts.kept == 0:
                return _nothing_left()
            if counts.too_many_rejected and not row.accept_rejected:
                return many_rejected(counts.asked, counts.asked - counts.kept, all_there=True)
            return _freeze(datasets, draft.id)
        except DatasetsError as error:
            return Stopped(code=error.code, reason=error.detail, next_step=error.next_step)

    def _only_questions(
        self,
        row: RunRow,
        spec: DistilSpec,
        draft: DatasetVersion | None,
        should_stop: Callable[[], bool],
    ) -> Frozen | Stopped:
        if row.teachers:
            return self._questions_for_each_teacher(row, spec, should_stop)
        added = None if row.rows_added is None else RowsAdded.model_validate(row.rows_added)
        if draft is None or added is None:
            draft, added = self._fill(row, spec, draft, should_stop)
        if added.questions == added.validation_rows:
            return _no_question_left(added.questions_in_test_data)
        return _freeze(registry.get(Datasets), draft.id)

    def _questions_for_each_teacher(
        self, row: RunRow, spec: DistilSpec, should_stop: Callable[[], bool]
    ) -> Frozen | Stopped:
        """One version for each of them, because each one scores in its own stage of the training.
        So the version says who scores its rows."""
        datasets = registry.get(Datasets)
        made: list[Frozen] = []
        in_test_data = 0
        for one in working(row):
            if there := self._frozen(one.dataset_version_id):
                made.append(there)
                continue
            draft = datasets.create_draft(
                project_id=row.project_id,
                name=f"{row.name}: scored by {one.name}"[:200],
                line_id=row.line_id,
            )
            filling = _Filling(self, row, spec, should_stop, teacher=one)
            datasets.add_rows(draft.id, filling.rows())
            added = filling.added()
            in_test_data += added.questions_in_test_data
            if added.questions == added.validation_rows:  # The others can go on without it.
                datasets.delete_version(draft.id)
                continue
            made.append(_freeze(datasets, draft.id))
            before = row.rows_added and RowsAdded.model_validate(row.rows_added)
            self._service.change(
                row.id,
                rows_added=(added.plus(before) if before else added).model_dump(mode="json"),
                **changed(row, {one.id: {"dataset_version_id": made[-1].version_id}}),
            )
            row = self._service.row(row.id)
        return made[0] if made else _no_question_left(in_test_data)

    @staticmethod
    def _frozen(version_id: str | None) -> Frozen | None:
        if version_id is None:
            return None
        try:
            version = registry.get(Datasets).get_version(version_id)
        except VersionNotFoundError:  # Somebody deleted it.
            return None
        return None if version.digest is None else Frozen(version.id, version.digest)

    @staticmethod
    def _draft(row: RunRow) -> DatasetVersion | None:
        if row.dataset_version_id is None:
            return None
        try:
            return registry.get(Datasets).get_version(row.dataset_version_id)
        except VersionNotFoundError:  # Somebody deleted it.
            return None

    def _keep(self, run_id: str, added: RowsAdded) -> RowsAdded:
        self._service.change(run_id, rows_added=added.model_dump(mode="json"))
        return added

    # --- 1. fill ------------------------------------------------------------------------

    def _count_what_nobody_asked(self, row: RunRow, spec: DistilSpec) -> None:
        choice = spec.distillation
        chosen = self.prompts.chosen(
            row.prompt_set_id, choice.prompts.use, spec.run.seed, choice.prompts.categories
        )
        there = self.answers.there(row.id)
        missing = [
            pair for pair in product(chosen, range(choice.answers_per_prompt)) if pair not in there
        ]
        self.answers.leave_out(row.id, missing, WhyRejected.NOT_ASKED)

    def _fill(
        self,
        row: RunRow,
        spec: DistilSpec,
        old: DatasetVersion | None,
        should_stop: Callable[[], bool],
    ) -> tuple[DatasetVersion, RowsAdded]:
        datasets = registry.get(Datasets)
        if old is not None:  # The app stopped in the middle, so nobody knows what is in it.
            with suppress(VersionNotFoundError):
                datasets.delete_version(old.id)
        draft = datasets.create_draft(
            project_id=row.project_id, name=row.name[:200], line_id=row.line_id
        )
        self._service.change(row.id, dataset_version_id=draft.id, rows_added=None)
        filling = _Filling(self, row, spec, should_stop)
        datasets.add_rows(draft.id, filling.rows())
        added = filling.added()
        if row.teachers:
            added = self._look_for_contradictions(row, added)
        return draft, self._keep(row.id, added)

    def _look_for_contradictions(self, row: RunRow, added: RowsAdded) -> RowsAdded:
        """Among the answers that the student is going to learn. The texts are not kept twice."""
        said: list[Said] = []
        for part in batched(self.answers.kept(row.id), _AT_ONCE):
            texts = self.prompts.at(row.prompt_set_id, {answer.place for answer in part})
            said += [
                Said(
                    place=answer.place,
                    sample=answer.sample,
                    teacher_id=(answer.written_with or {}).get("model_id", ""),
                    prompt=texts[answer.place].messages[-1].content,
                    answer=answer.text,
                )
                for answer in part
            ]
        pairs, count = contradictions(said)
        self._service.change(
            row.id, contradictions=[pair.model_dump(mode="json") for pair in pairs]
        )
        return added.model_copy(update={"contradictions": count})

    def validation_places(self, run_id: str, seed: int) -> set[int]:
        """Whole prompts, so that two answers to one prompt never stand on both sides."""
        return self.some_of(self.answers.kept_places(run_id), seed)

    @staticmethod
    def some_of(places: Sequence[int], seed: int) -> set[int]:
        if len(places) < FEWEST_FOR_VALIDATION:
            return set()
        count = min(MOST_VALIDATION, max(1, round(len(places) * VALIDATION_SHARE)))
        # Another seed than the one of the sample, which would take its first prompts again.
        return {places[at] for at in choose([str(place) for place in places], count, seed + 1)}

    # --- 3. take the results --------------------------------------------------------------

    def _take_results(self, run_id: str, version_id: str, added: RowsAdded) -> None:
        """`datasets` leaves a row out when no passage supports it. A person may put one back."""
        there = {row.position for row in registry.get(Datasets).iter_rows(version_id)}
        changes: list[dict[str, Any]] = []
        for key, position, why in self.answers.positions(run_id):
            now = None if position in there else WhyRejected.NOT_SUPPORTED.value
            if now != why:
                changes.append({"key": key, "why": now})
        self.answers.change(changes)
        of_experts = range(added.teacher_rows, added.teacher_rows + added.expert_copies)
        gone = sum(position not in there for position in of_experts)
        self._keep(run_id, added.model_copy(update={"experts_not_supported": gone}))


class _Filling:
    """The rows of one draft, in their order, and the numbers about them."""

    def __init__(
        self,
        assembly: Assembly,
        row: RunRow,
        spec: DistilSpec,
        should_stop: Callable[[], bool],
        *,
        teacher: TeacherOfRun | None = None,
    ) -> None:
        """With `teacher`, only the questions for this one."""
        self._teacher = teacher
        self._assembly = assembly
        self._row = row
        self._spec = spec
        self._should_stop = should_stop
        self._position = 0
        self._teacher_rows = 0
        self._experts = 0
        self._in_test_data = 0
        self._validation = 0
        self._questions = 0
        self._questions_in_test_data = 0

    def added(self) -> RowsAdded:
        return RowsAdded(
            teacher_rows=self._teacher_rows,
            expert_rows=self._experts,
            expert_copies=self._position - self._teacher_rows - self._questions,
            experts_in_test_data=self._in_test_data,
            validation_rows=self._validation,
            questions=self._questions,
            questions_in_test_data=self._questions_in_test_data,
        )

    def rows(self) -> Iterator[NewRow]:
        if self._spec.distillation.is_on_policy:
            yield from self._only_questions()
            return
        yield from self._of_the_teacher()
        self._teacher_rows = self._position
        if self._spec.distillation.experts is not None:
            yield from self._of_experts(self._spec.distillation.experts)

    def _only_questions(self) -> Iterator[NewRow]:
        prompts, set_id, seed = self._assembly.prompts, self._row.prompt_set_id, self._spec.run.seed
        choice = self._spec.distillation.prompts
        places = prompts.chosen(set_id, choice.use, seed, choice.categories)
        if self._teacher is not None:
            whose = prompts.teacher_of_each(set_id, self._spec.distillation)
            places = [place for place in places if whose(place) == self._teacher.id]
        validation = self._assembly.some_of(places, seed)
        for part in batched(places, _AT_ONCE):
            texts = prompts.at(set_id, set(part))
            rows = [
                _question(
                    texts[place], split=Split.VALIDATION if place in validation else Split.TRAIN
                )
                for place in part
            ]
            hits = self._test_data(rows)
            self._questions_in_test_data += len(hits)
            clean = [row for place, row in enumerate(rows) if place not in hits]
            self._questions += len(clean)
            yield from self._count(clean)

    def _of_the_teacher(self) -> Iterator[NewRow]:
        answers, prompts = self._assembly.answers, self._assembly.prompts
        keep_reasoning = self._spec.distillation.keep_reasoning
        validation = self._assembly.validation_places(self._row.id, self._spec.run.seed)
        for part in batched(answers.kept(self._row.id), _AT_ONCE):
            texts = prompts.at(self._row.prompt_set_id, {answer.place for answer in part})
            rows = [
                _teacher_row(
                    answer,
                    texts[answer.place],
                    split=Split.VALIDATION if answer.place in validation else Split.TRAIN,
                    keep_reasoning=keep_reasoning,
                )
                for answer in part
            ]
            hits = self._test_data(rows)
            changes: list[dict[str, Any]] = []
            clean: list[NewRow] = []
            for place, (answer, row) in enumerate(zip(part, rows, strict=True)):
                if place in hits:
                    why = WhyRejected.IN_TEST_DATA.value
                    changes.append({"key": answer.key, "why": why, "position": None})
                    continue
                changes.append(
                    {"key": answer.key, "why": None, "position": self._position + len(clean)}
                )
                clean.append(row)
            answers.change(changes)
            yield from self._count(clean)

    def _of_experts(self, choice: ExpertRows) -> Iterator[NewRow]:
        for part in batched(rows_of(choice), _AT_ONCE):
            # A repair shows the student the rows of its own task again, and most of them come
            # from its first teacher.
            rows = [
                as_new_row(row)
                if self._spec.distillation.repairs is None
                else as_new_row(row, origin=row.origin)
                for row in part
            ]
            hits = self._test_data(rows)
            self._in_test_data += len(hits)
            clean = [row for place, row in enumerate(rows) if place not in hits]
            self._experts += len(clean)
            for row in clean:
                # To measure with, once is enough.
                times = choice.weight if row.split is Split.TRAIN else 1
                yield from self._count([row] * times)

    def _test_data(self, rows: Sequence[NewRow]) -> set[int]:
        """Test sets can have changed since the prompts were added."""
        if self._should_stop():
            raise StoppedEarlyError
        return set(registry.get(Datasets).find_test_overlaps(self._row.line_id, rows))

    def _count(self, rows: Sequence[NewRow]) -> Sequence[NewRow]:
        self._position += len(rows)
        self._validation += sum(row.split is Split.VALIDATION for row in rows)
        return rows


def _teacher_row(
    answer: AnswerRow, prompt: Prompt, *, split: Split, keep_reasoning: bool
) -> NewRow:
    assert answer.written_with is not None
    text = answer_text(answer, keep_reasoning=keep_reasoning)
    return NewRow(
        kind=RowKind.CHAT,
        messages=(*as_row_messages(prompt), RowMessage(role="assistant", content=text)),
        origin=RowOrigin.TEACHER,
        category=prompt.category,
        split=split,
        citations=prompt.citations,
        teacher=TeacherRecord(**answer.written_with),
    )


def _question(prompt: Prompt, *, split: Split) -> NewRow:
    return NewRow(
        kind=RowKind.CHAT,
        purpose=RowPurpose(QUESTION_ROWS),
        messages=as_row_messages(prompt),
        origin=RowOrigin.IMPORT,
        category=prompt.category,
        split=split,
        citations=prompt.citations,
    )


def _freeze(datasets: Datasets, draft_id: str) -> Frozen:
    frozen = datasets.freeze(draft_id)
    if frozen.id != draft_id:  # The same rows are in a version that was there before.
        datasets.delete_version(draft_id)
    assert frozen.digest is not None
    return Frozen(frozen.id, frozen.digest)


def _no_question_left(in_test_data: int) -> Stopped:
    return Stopped(
        code=NOTHING_LEFT,
        reason=f"No question is left to learn from. {in_test_data:,} of them are in "
        "a test set of this model line too.",
        next_step="Cancel this distillation, and start it with other prompts.",
    )


def _nothing_left() -> Stopped:
    return Stopped(
        code=NOTHING_LEFT,
        reason="No answer of the teacher is left, so there is nothing to learn from.",
        next_step="Look at the reasons. Then cancel this distillation, and change the prompts, the "
        "teacher or its settings.",
    )


def _check_stopped(found: SupportCounts) -> Stopped:
    return Stopped(
        code=CHECK_STOPPED,
        reason=f"The check of the answers against their passages stopped with {found.waiting:,} "
        f"open. {found.problem or ''}".strip(),
        next_step=found.next_step or "Go on to check the rest.",
    )
