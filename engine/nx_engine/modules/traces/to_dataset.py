"""Puts accepted better answers into a draft of a dataset (TRC-4).

Each case is then for training for good, so one that is for testing stays out (TRC-6).
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from itertools import batched

from sqlalchemy import ColumnElement, and_, func, select

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import (
    DatasetsError,
    DatasetVersion,
    NewRow,
    RowKind,
    TeacherRecord,
    TraceUse,
    VersionState,
)
from nx_engine.contracts.traces import CaseSide, CaseTakenError, TraceNotFoundError, TracesError
from nx_engine.modules.traces.better import BetterState
from nx_engine.modules.traces.cases import Cases
from nx_engine.modules.traces.forgetting import is_shown
from nx_engine.modules.traces.models import (
    BetterRow,
    ConversationRow,
    DatasetCheckedRow,
    DeletedInDatasetRow,
    TraceRow,
)
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.rows import row_of

MOST_ROWS = 5_000
"""Answers that go into a dataset in one step (proposed)."""
_AT_ONCE = 500


class NothingToAddError(TracesError):
    code = "traces.nothing_to_add"
    status = 409
    next_step = "Accept better answers in the review first."


class DraftNotUsableError(TracesError):
    code = "traces.draft_not_usable"
    status = 409
    next_step = "Choose a draft of this project, or start a new dataset."


class NothingLeftBehindError(TracesError):
    code = "traces.nothing_left_behind"
    status = 409
    next_step = "Reload the page."


class WhyNotAdded(StrEnum):
    """Why an accepted answer did not get into the dataset."""

    FOR_TESTING = "for_testing"
    """Its case, or a near copy of it, is for testing or was kept out."""
    NO_ROW = "no_row"
    """It has pictures or files, or the agent gave no answer to compare with."""
    MODEL_NOT_ALLOWED = "model_not_allowed"
    """The licence gate does not allow to train with what the model of the agent wrote."""


@dataclass(frozen=True, slots=True, kw_only=True)
class DatasetWish:
    kind: RowKind
    name: str | None = None
    """For a new dataset."""
    version_id: str | None = None
    """Or a draft that is there."""
    line_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Added:
    version_id: str
    dataset_name: str
    rows: int
    left_out: Mapping[WhyNotAdded, int]


@dataclass(frozen=True, slots=True, kw_only=True)
class LeftBehind:
    """A version of a dataset with rows of traces that were deleted since then. A person has to
    look at it, because the app cannot say what happens to rows that a model learned from."""

    version: DatasetVersion
    row_ids: tuple[str, ...]
    last_at: datetime


@dataclass(frozen=True, slots=True)
class _Candidate:
    better: BetterRow
    trace: TraceRow
    row: NewRow


class ToDataset:
    def __init__(self, ports: Ports, cases: Cases) -> None:
        self._ports = ports
        self._cases = cases
        self._turn = threading.Lock()
        """Two clicks would each add the same answers."""

    def ready(self, project_id: str) -> int:
        """Accepted answers that are in no dataset, or in one that was deleted."""
        self._follow_versions(project_id)
        is_ready = self._is_ready(project_id)
        with self._ports.read_session() as session:
            found = (
                select(func.count())
                .select_from(BetterRow)
                .join(TraceRow, TraceRow.id == BetterRow.trace_id)
            )
            return session.scalar(found.where(*is_ready)) or 0

    def add(self, project_id: str, wish: DatasetWish) -> Added:
        """Puts all accepted answers of the project there, the oldest request first."""
        with self._turn:
            self._follow_versions(project_id)
            # So that no empty dataset begins, because all of them turn out to be for testing.
            self._cases.compare_soon(project_id)
            left_out: Counter[WhyNotAdded] = Counter()
            candidates = self._candidates(project_id, wish.kind, left_out)
            if not candidates:
                raise NothingToAddError(_why_nothing(left_out))
            draft = self._draft(project_id, wish)
            candidates = self._claim(candidates, draft, left_out)
            if candidates:
                self._ports.datasets().add_rows(draft.id, [it.row for it in candidates])
                self._note(project_id, draft, candidates)
        return Added(
            version_id=draft.id,
            dataset_name=draft.dataset_name,
            rows=len(candidates),
            left_out=+left_out,
        )

    def _is_ready(self, project_id: str) -> tuple[ColumnElement[bool], ...]:
        return (
            BetterRow.project_id == project_id,
            BetterRow.state == BetterState.ACCEPTED,
            BetterRow.dataset_version_id.is_(None),
            is_shown(self._ports.now()),
        )

    def _follow_versions(self, project_id: str) -> None:
        """When a version was deleted, a later one can have its rows. Else they are free again."""
        version_id = BetterRow.dataset_version_id
        mine = and_(BetterRow.project_id == project_id, version_id.is_not(None))
        with self._ports.read_session() as session:
            versions = session.scalars(select(version_id).where(mine).distinct()).all()
        deleted = [it for it in versions if it is not None and self._version(it) is None]
        if not deleted:
            return
        with self._ports.session() as session:
            answers = session.scalars(select(BetterRow).where(mine, version_id.in_(deleted))).all()
            uses = self._ports.datasets().trace_uses({it.trace_id for it in answers})
            now_in = {use.trace_id: use.version_id for use in uses}
            for answer in answers:
                answer.dataset_version_id = now_in.get(answer.trace_id)
                if answer.dataset_version_id is None:
                    answer.dataset_name = None

    def _candidates(
        self, project_id: str, kind: RowKind, left_out: Counter[WhyNotAdded]
    ) -> list[_Candidate]:
        is_ready = self._is_ready(project_id)
        found = (
            select(BetterRow, TraceRow, ConversationRow.side)
            .join(TraceRow, TraceRow.id == BetterRow.trace_id)
            .join(ConversationRow, ConversationRow.id == TraceRow.conversation_id)
            .where(*is_ready)
            .order_by(TraceRow.at, TraceRow.id)
            .limit(MOST_ROWS)
        )
        with self._ports.read_session() as session:
            rows = session.execute(found).all()
        models = _Models(self._ports, project_id)
        candidates = []
        for better, trace, side in rows:
            if side not in {CaseSide.FREE, CaseSide.TRAINING}:
                left_out[WhyNotAdded.FOR_TESTING] += 1
                continue
            row = row_of(trace, better, kind)
            if row is None:
                left_out[WhyNotAdded.NO_ROW] += 1
                continue
            if row.preference is not None:
                is_allowed, record = models.of(trace)
                if not is_allowed:
                    left_out[WhyNotAdded.MODEL_NOT_ALLOWED] += 1
                    continue
                row = replace(row, preference=replace(row.preference, rejected_teacher=record))
            candidates.append(_Candidate(better, trace, row))
        return candidates

    def _draft(self, project_id: str, wish: DatasetWish) -> DatasetVersion:
        datasets = self._ports.datasets()
        try:
            if wish.version_id is None:
                return datasets.create_draft(
                    project_id=project_id, name=wish.name, line_id=wish.line_id
                )
            draft = datasets.get_version(wish.version_id)
        except DatasetsError as error:
            raise DraftNotUsableError(error.detail, next_step=error.next_step) from None
        if draft.project_id != project_id or draft.state is not VersionState.DRAFT:
            raise DraftNotUsableError("This is no draft of the project.")
        return draft

    def _claim(
        self, candidates: list[_Candidate], draft: DatasetVersion, left_out: Counter[WhyNotAdded]
    ) -> list[_Candidate]:
        """From here on, the cases are for training for good."""
        while candidates:
            try:
                self._cases.use_for(
                    [it.trace.id for it in candidates],
                    CaseSide.TRAINING,
                    used_by=f"dataset “{draft.dataset_name}”",
                )
                break
            except CaseTakenError as error:
                taken = set(error.trace_ids)
                left_out[WhyNotAdded.FOR_TESTING] += len(taken)
                candidates = [it for it in candidates if it.trace.id not in taken]
            except TraceNotFoundError:  # Deleted a moment ago.
                candidates = self._still_here(candidates)
        return candidates

    def _still_here(self, candidates: Sequence[_Candidate]) -> list[_Candidate]:
        here: set[str] = set()
        with self._ports.read_session() as session:
            for some in batched(candidates, _AT_ONCE):
                ids = [it.trace.id for it in some]
                shown = select(TraceRow.id).where(TraceRow.id.in_(ids), is_shown(self._ports.now()))
                here.update(session.scalars(shown))
        return [it for it in candidates if it.trace.id in here]

    def _note(
        self, project_id: str, draft: DatasetVersion, candidates: Sequence[_Candidate]
    ) -> None:
        with self._ports.session() as session:
            for some in batched(candidates, _AT_ONCE):
                rows = session.scalars(
                    select(BetterRow).where(BetterRow.id.in_([it.better.id for it in some]))
                )
                for row in rows:
                    row.dataset_version_id, row.dataset_name = draft.id, draft.dataset_name
            self._ports.security.audit.record(
                "traces.better_answers_added",
                "dataset_version",
                draft.id,
                {"row_count": len(candidates), "dataset": draft.dataset_name[:200]},
                project_id=project_id,
                session=session,
            )

    # Traces that were deleted after they went into a dataset

    def left_behind(self, project_id: str) -> list[LeftBehind]:
        """Versions that still have rows of deleted traces, also later ones that took them over.
        Without those that somebody has looked after since then."""
        deleted, checked = DeletedInDatasetRow, DatasetCheckedRow
        with self._ports.read_session() as session:
            gone = {
                trace_id: at
                for trace_id, at in session.execute(
                    select(deleted.trace_id, deleted.at).where(deleted.project_id == project_id)
                )
            }
            looked_at = {
                version_id: at
                for version_id, at in session.execute(
                    select(checked.dataset_version_id, checked.at).where(
                        checked.project_id == project_id
                    )
                )
            }
        if not gone:
            return []
        rows: dict[str, list[TraceUse]] = {}
        for use in self._ports.datasets().trace_uses(gone):
            seen = looked_at.get(use.version_id)
            if seen is None or gone[use.trace_id] > seen:
                rows.setdefault(use.version_id, []).append(use)
        found = []
        for version_id, uses in rows.items():
            version = self._version(version_id)
            if version is not None and version.project_id == project_id:
                last_at = max(gone[use.trace_id] for use in uses)
                row_ids = tuple(use.row_id for use in uses)
                found.append(LeftBehind(version=version, row_ids=row_ids, last_at=last_at))
        return sorted(found, key=lambda it: it.last_at, reverse=True)

    def _version(self, version_id: str) -> DatasetVersion | None:
        try:
            return self._ports.datasets().get_version(version_id)
        except DatasetsError:
            return None

    def without_deleted(self, project_id: str, version_id: str) -> DatasetVersion:
        """Begins the next version of the dataset, without the rows of deleted traces."""
        with self._turn:
            left = next(
                (it for it in self.left_behind(project_id) if it.version.id == version_id), None
            )
            if left is None:
                raise NothingLeftBehindError("This version has no rows of deleted traces.")
            try:
                draft = self._ports.datasets().create_draft(
                    project_id=project_id,
                    line_id=left.version.line_id,
                    parent_version_id=version_id,
                    without_rows=left.row_ids,
                )
            except DatasetsError as error:
                raise DraftNotUsableError(error.detail, next_step=error.next_step) from None
        self._ports.security.audit.record(
            "traces.version_without_deleted",
            "dataset_version",
            draft.id,
            {"row_count": len(left.row_ids), "parent_version_id": version_id},
            project_id=project_id,
        )
        return draft

    def settle_left_behind(self, project_id: str, version_id: str) -> None:
        """Somebody has looked after the rows in this version."""
        left = next(
            (it for it in self.left_behind(project_id) if it.version.id == version_id), None
        )
        if left is None:
            return
        with self._ports.session() as session:
            session.merge(
                DatasetCheckedRow(
                    project_id=project_id, dataset_version_id=version_id, at=left.last_at
                )
            )
            self._ports.security.audit.record(
                "traces.dataset_checked",
                "dataset_version",
                version_id,
                {"row_count": len(left.row_ids)},
                project_id=project_id,
                session=session,
            )


class _Models:
    """Which models may teach by an answer that was not good enough. A pair for training holds
    it, so the licence gate has to allow its model as a teacher, like any other."""

    def __init__(self, ports: Ports, project_id: str) -> None:
        self._ports = ports
        self._project_id = project_id
        self._known: dict[str, tuple[bool, TeacherRecord | None]] = {}
        self._ids: dict[str, str] | None = None

    def of(self, trace: TraceRow) -> tuple[bool, TeacherRecord | None]:
        if trace.version_id is not None:
            return True, None  # A tuned model of the company itself.
        name = trace.model or ""
        if name not in self._known:
            self._known[name] = self._ask(name)
        return self._known[name]

    def _ask(self, name: str) -> tuple[bool, TeacherRecord | None]:
        if self._ids is None:
            # The gateway writes down what the user calls a model, and the gate wants its ID.
            targets = self._ports.router().list_targets()
            self._ids = {it.name: it.model_id for it in targets if it.model_id}
        decision = self._ports.catalogue().licence_check(
            self._ids.get(name, name), Purpose.TEACHER, project_id=self._project_id
        )
        return decision.allowed, TeacherRecord(
            model_id=decision.model_id,
            provider=decision.provider or "unknown",
            terms_version=decision.terms_version,
            prompt_version=None,
            approver=decision.approved_by,
            terms_name=decision.terms_name,
            approval_id=decision.approval_id,
        )


_IN_WORDS = {
    WhyNotAdded.FOR_TESTING: "for testing",
    WhyNotAdded.MODEL_NOT_ALLOWED: "where the model of the agent may not be used for training",
    WhyNotAdded.NO_ROW: "with a picture, a file or no first answer to compare with",
}


def _why_nothing(left_out: Mapping[WhyNotAdded, int]) -> str:
    if not left_out:
        return "No accepted answer waits for a dataset."
    reasons = [f"{count:,} {_IN_WORDS[why]}" for why, count in sorted(left_out.items())]
    return f"No accepted answer can be used for this: {', '.join(reasons)}."
