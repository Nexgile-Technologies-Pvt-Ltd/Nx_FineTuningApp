"""What people write down while they look at the cases of a run (EVL-9).

A test case never becomes training data, because a model could then learn the answer by heart.
What a failed case can give is an idea for a new, different example. Such an idea is kept
here, and it is refused when it only repeats the case.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from enum import StrEnum

from sqlalchemy import ColumnElement, select

from nx_engine.contracts.evaluation import EvaluationError
from nx_engine.contracts.security import Audit, AuditCategory
from nx_engine.core.ids import new_id
from nx_engine.modules.evaluation.cases import Case
from nx_engine.modules.evaluation.models import CaseNoteRow
from nx_engine.modules.evaluation.testsets import SessionFactory

ALIKE = 0.8
"""From this share of equal words on, an idea counts as the test case itself (proposed)."""


class NoteKind(StrEnum):
    NOTE = "note"
    WRONG_CASE = "wrong_case"
    """The question or its right answer is wrong. The test set needs a correction."""
    TRAINING_IDEA = "training_idea"
    """An idea for a new, different example. It never holds the case itself."""


class NoteNotFoundError(EvaluationError):
    code = "evaluation.note_not_found"
    next_step = "Load the page again. Someone may have removed the note."


class IdeaIsTestCaseError(EvaluationError):
    code = "evaluation.idea_not_allowed"
    next_step = (
        "Describe a different example of the same kind: other names, other numbers, "
        "another document."
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseNote:
    id: str
    kind: NoteKind
    text: str
    created_at: datetime
    test_set_id: str
    case_id: str
    run_id: str
    """The run in which somebody wrote it. Together with the case, it is the way back."""


class Notes:
    def __init__(
        self,
        session: SessionFactory,
        audit: Audit,
        *,
        read: SessionFactory,
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read = read
        self._audit = audit
        self._clock = clock

    def add(self, run_id: str, case: Case, kind: NoteKind, text: str) -> CaseNote:
        """Raises IdeaIsTestCaseError when a training idea repeats the test case."""
        text = text.strip()
        if kind is NoteKind.TRAINING_IDEA and repeats(text, case.text.question):
            raise IdeaIsTestCaseError(
                "This is almost the test question itself. A model that has trained on a test case "
                "knows its answer by heart, and the test then says nothing."
            )
        row = CaseNoteRow(
            id=new_id(),
            case_id=case.id,
            case_key=case.key,
            test_set_id=case.test_set_id,
            run_id=run_id,
            kind=kind.value,
            text=text,
            created_at=self._clock(),
        )
        with self._session() as db:
            db.add(row)
            self._audit.record(
                "evaluation.note_added",
                "test_case",
                case.id,
                {"note_id": row.id, "kind": kind.value, "run_id": run_id},
                category=AuditCategory.TEST,
                session=db,
            )
            db.flush()
            return _note(row)

    def remove(self, note_id: str) -> None:
        with self._session() as db:
            row = db.get(CaseNoteRow, note_id)
            if row is None:
                raise NoteNotFoundError(f"There is no note with the ID {note_id}.")
            self._audit.record(
                "evaluation.note_removed",
                "test_case",
                row.case_id,
                {"note_id": row.id, "kind": row.kind, "run_id": row.run_id},
                category=AuditCategory.TEST,
                session=db,
            )
            db.delete(row)

    def of_case(self, case: Case) -> Sequence[CaseNote]:
        """Also those from other runs, and from earlier versions of the case."""
        return self._find(CaseNoteRow.case_key == case.key)

    def of_test_set(self, test_set_id: str, kind: NoteKind | None = None) -> Sequence[CaseNote]:
        found = self._find(CaseNoteRow.test_set_id == test_set_id)
        return [note for note in found if kind is None or note.kind is kind]

    def _find(self, where: ColumnElement[bool]) -> Sequence[CaseNote]:
        with self._read() as db:
            rows = db.scalars(select(CaseNoteRow).where(where).order_by(CaseNoteRow.id.desc()))
            return [_note(row) for row in rows]


def repeats(idea: str, question: str) -> bool:
    """Whether an idea is the question itself, with a word more or less around it."""
    ours, theirs = _words(idea), _words(question)
    if not theirs:
        return False
    match = SequenceMatcher(None, ours, theirs, autojunk=False)
    same = sum(block.size for block in match.get_matching_blocks())
    return same / len(theirs) >= ALIKE


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())


def _note(row: CaseNoteRow) -> CaseNote:
    return CaseNote(
        id=row.id,
        kind=NoteKind(row.kind),
        text=row.text,
        created_at=row.created_at,
        test_set_id=row.test_set_id,
        case_id=row.case_id,
        run_id=row.run_id,
    )
