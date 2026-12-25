"""Which documents a version was made from, also through a model of our own that wrote its rows (DAT-12, DST-11).

An answer can repeat what is in the documents that its teacher learned from, and it cites none of them. So whoever may
not see those documents may not ask the student either.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, and_, exists, select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import RowPurpose, VersionNotFoundError
from nx_engine.contracts.registry import Registry, Version
from nx_engine.contracts.registry import VersionNotFoundError as ModelNotFoundError
from nx_engine.core.errors import NotAvailableError
from nx_engine.modules.datasets.models import (
    DatasetRecord,
    MemberRecord,
    PassageRow,
    PreferenceRecord,
    RowPassage,
    RowRecord,
    TeacherRow,
    VersionRecord,
)

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService


@dataclass(frozen=True, slots=True)
class Behind:
    """The documents behind a version by ID."""

    names: dict[str, str]
    unknown: dict[str, str] = field(default_factory=dict)
    """What stands for data that this project cannot name, by the ID of the model that learned from it."""


def documents_in(session: Session, version_key: int) -> dict[str, str]:
    """The documents that the rows of a version cite, without the rows that are left out."""
    found = session.execute(
        select(PassageRow.document_id, PassageRow.document_name)
        .distinct()
        .join(RowPassage, RowPassage.passage_key == PassageRow.key)
        .join(MemberRecord, MemberRecord.rev == RowPassage.rev)
        .where(MemberRecord.version_key == version_key, MemberRecord.left_out.is_(None))
        .order_by(PassageRow.document_id, PassageRow.document_name)
    )
    return {document_id: name for document_id, name in found}


def rows_without_document(session: Session, version_key: int) -> int:
    """What a person wrote or a file brought can come from anywhere."""
    found = (
        select(RowRecord.rev)
        .join(MemberRecord, MemberRecord.rev == RowRecord.rev)
        .where(
            _is_answer_of(version_key),
            ~exists().where(RowPassage.rev == RowRecord.rev),
        )
    )
    return len(session.scalars(found).all())


def _is_answer_of(version_key: int) -> ColumnElement[bool]:
    """An answer that says "I do not know" holds nothing of a document, and neither does a question."""
    return and_(
        MemberRecord.version_key == version_key,
        MemberRecord.left_out.is_(None),
        RowRecord.purpose == RowPurpose.ANSWER.value,
    )


def _teachers_of(session: Session, version_key: int) -> set[str]:
    """The IDs under which `registry` could know the models that wrote the answers.

    `llm` names a version of the registry as the version of the model that ran.
    """
    member = MemberRecord
    wrote = (
        select(RowRecord.teacher_key)
        .distinct()
        .join(member, member.rev == RowRecord.rev)
        .where(_is_answer_of(version_key))
    )
    worse = (
        select(PreferenceRecord.rejected_teacher_key)
        .distinct()
        .join(RowRecord, RowRecord.rev == PreferenceRecord.rev)
        .join(member, member.rev == RowRecord.rev)
        .where(_is_answer_of(version_key))
    )
    keys = {key for query in (wrote, worse) for key in session.scalars(query) if key is not None}
    found = session.execute(
        select(TeacherRow.model_id, TeacherRow.model_version).where(TeacherRow.key.in_(keys))
    )
    return {it for ids in found for it in ids if it}


class Learned:
    """Goes from a version to the models that wrote its rows, to what they learned from, and so on."""

    def __init__(self, datasets: DatasetsService, models: Callable[[], Registry]) -> None:
        self._datasets = datasets
        self._models = models

    def behind(self, session: Session, version: VersionRecord) -> Behind:
        dataset = session.get_one(DatasetRecord, version.dataset_id)
        names: dict[str, str] = {}
        unknown: dict[str, str] = {}
        seen: set[str] = set()
        # The ID of a model, the teacher that leads to it, and whether it is surely one of our own.
        waiting = [(it, "", False) for it in sorted(_teachers_of(session, version.key))]
        while waiting:
            model_id, teacher, is_own = waiting.pop()
            if model_id in seen:
                continue
            seen.add(model_id)
            model = self._model(model_id)
            if model is None and not is_own:
                continue  # The model of a provider.
            if model is not None:
                teacher = teacher or f"{model.base.name} {model.name}"
            learned_from = self._versions(session, model, dataset.project_id)
            if model is None or learned_from is None:
                unknown[model_id] = f"Data of the teacher {teacher} that this project cannot name"
                continue
            for one in learned_from:
                for document_id, name in documents_in(session, one.key).items():
                    names.setdefault(document_id, f"{name} (known to the teacher {teacher})")
                if rows_without_document(session, one.key):
                    unknown[model_id] = f"Rows of the teacher {teacher} that name no document"
                waiting += [(it, teacher, False) for it in _teachers_of(session, one.key)]
            waiting += [(it.model_id, teacher, False) for it in model.teachers]
            if model.parent_version_id is not None:
                waiting.append((model.parent_version_id, teacher, True))
        return Behind(names | documents_in(session, version.key), unknown)

    def _model(self, model_id: str) -> Version | None:
        try:
            return self._models().get(model_id)
        except (ModelNotFoundError, NotAvailableError):
            return None

    def _versions(
        self, session: Session, model: Version | None, project_id: str
    ) -> list[VersionRecord] | None:
        """What a model learned from. None when it does not say so, when it or a dataset is gone, or when it belongs
        to another project, because the names of those documents are not for the people of this one."""
        if model is None or model.project_id != project_id or not model.datasets:
            return None
        try:
            return [
                self._datasets.find(session, ref.dataset_version_id)[0] for ref in model.datasets
            ]
        except VersionNotFoundError:
            return None
