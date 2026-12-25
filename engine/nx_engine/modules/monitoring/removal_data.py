"""Finds everything that a withdrawn document or a person touched (MON-9).

The way goes forwards: from the documents to the rows, from the rows to the dataset versions, and
from those to the model versions. Three things carry the data further: a version that went on from
another one, a student that learned from the answers of an affected version, and an export.

It only reads. Each thing that is found says why it is in the list.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from nx_engine.contracts.datasets import (
    DatasetRow,
    DatasetsError,
    DatasetVersion,
    TeacherRecord,
    VersionState,
)
from nx_engine.contracts.evaluation import EvaluationError, SourcedCase
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.registry import (
    MAX_LIMIT,
    Direction,
    Health,
    NodeKind,
    RegistryError,
    TraceNode,
    Version,
    VersionStatus,
)
from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    Audit,
    AuditFilter,
    Security,
    UnderHoldError,
)
from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    DocumentState,
    SourcesError,
    iter_documents,
)
from nx_engine.contracts.training import Run, Training
from nx_engine.modules.monitoring.names import NameSearch, SpellingBook, pattern
from nx_engine.modules.monitoring.ports import amount, texts_in
from nx_engine.modules.monitoring.refresh_data import DataParts, documents_now

IN_SERVICE = (
    VersionStatus.LIVE,
    VersionStatus.CANARY,
    VersionStatus.SHADOW,
    VersionStatus.ROLLBACK_TARGET,
)
"""Something would break if a version with one of these states went without a replacement."""
_COPIES = {
    "datasets.version_exported": "Rows of a dataset",
    "registry.version_exported": "A model with everything that belongs to it",
    "evaluation.test_set_exported": "A test set",
    "evaluation.run_exported": "The cases, answers and results of a test",
}
_LOOK = "A removal looks for the name of a person."
"""Stands in the list of looks at blind cases, so it never names the person."""
_ANSWERS_STAY_DAYS = 30
"""So long `llm` keeps an answer (`KEEP_DAYS` there). Its contract does not say it yet."""


class TouchedKind(StrEnum):
    DOCUMENT = "document"
    DATASET = "dataset"
    VERSION = "version"
    TEST_SET = "test_set"
    PROMPTS = "prompts"
    """What teachers were asked, and what they answered. Known only when it is deleted."""
    COPY = "copy"
    """An export that left the app. Nobody can delete it from here."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Subject:
    """What has to go."""

    project_id: str
    document_ids: tuple[str, ...]
    spellings: tuple[str, ...] = ()
    """The confirmed ways to write the name of a person."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TouchedItem:
    kind: TouchedKind
    id: str
    name: str
    why: str
    line_id: str | None = None
    count: int = 0
    """Rows of a dataset version, or open cases of a test set."""
    total: int = 0
    blind: int = 0
    """Cases that nobody may read. The app says only how many there are."""
    keys: tuple[str, ...] = ()
    """All of these cases, for `evaluation`."""
    status: str = ""
    is_in_service: bool = False
    is_gone: bool = False
    """It was deleted before. What was made from it can still be there."""
    held: str | None = None
    """A legal hold protects it, so it stays until somebody ends the hold."""
    digest: str | None = None
    since: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RemovalNote:
    """A place where the app could not look, or cannot delete."""

    what: str
    why: str
    days: int | None = None
    """Counted from the search. After them it is gone by itself."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Found:
    items: tuple[TouchedItem, ...]
    notes: tuple[RemovalNote, ...]

    def of(self, kind: TouchedKind) -> list[TouchedItem]:
        return [it for it in self.items if it.kind is kind]


@dataclass(slots=True)
class _Rows:
    """The rows of one dataset version that have to go."""

    version: DatasetVersion
    ids: set[str] = field(default_factory=set)
    from_documents: int = 0
    with_name: int = 0
    from_teacher: int = 0

    def why(self) -> str:
        parts = []
        if self.from_documents:
            parts.append(f"{amount(self.from_documents, 'row')} made from the documents")
        if self.with_name:
            parts.append(f"{amount(self.with_name, 'row')} with the name in the text")
        if self.from_teacher:
            parts.append(f"{amount(self.from_teacher, 'row')} written by an affected model")
        return _sentence(parts)


class RowFilter:
    """Which rows have to go: those from a document, with the name, or by an affected teacher."""

    def __init__(self, subject: Subject, teachers: Collection[Version] = ()) -> None:
        self.document_ids = frozenset(subject.document_ids)
        self._name = pattern(subject.spellings) if subject.spellings else None
        self._teachers = tuple(teachers)

    def is_from_documents(self, row: DatasetRow) -> bool:
        return any(it.document_id in self.document_ids for it in row.citations)

    def has_name(self, row: DatasetRow) -> bool:
        return self._name is not None and self._name.search(text_of(row)) is not None

    def is_by_teacher(self, row: DatasetRow) -> bool:
        return row.teacher is not None and self.is_teacher(row.teacher)

    def is_teacher(self, record: TeacherRecord) -> bool:
        return any(is_teacher(it, record) for it in self._teachers)

    def takes_out(self, row: DatasetRow) -> bool:
        return self.is_from_documents(row) or self.is_by_teacher(row) or self.has_name(row)


def text_of(row: DatasetRow) -> str:
    """Everything in a row that a person could read."""
    said = [
        part
        for message in (*row.messages, *row.chosen, *row.rejected)
        for part in (message.content, *(call.arguments for call in message.tool_calls))
        if part
    ]
    return "\n".join(said)


def is_teacher(version: Version, record: TeacherRecord) -> bool:
    """Whether this version of ours wrote the rows. ``llm`` notes the exact weights that ran, and a
    version that is in the catalogue as a model has its ID there."""
    ran = record.model_version or ""
    digests = [file.digest for file in version.files]
    return version.id in (record.model_id, ran) or any(it in ran for it in digests)


class RemovalData:
    def __init__(
        self,
        parts: DataParts,
        projects: Projects,
        training: Training,
        audit: Audit,
        security: Security,
    ) -> None:
        self._parts = parts
        self._projects = projects
        self._training = training
        self._audit = audit
        self._security = security

    # A person, before anything is confirmed

    def look_for(self, project_id: str, names: Sequence[str]) -> SpellingBook:
        """Every way in which the project writes these names, in documents, rows and test cases."""
        book = SpellingBook(NameSearch(names))
        for document in self._documents(project_id):
            book.in_document(document.id, f"{document.name}\n{self._text(document)}")
        seen: set[str] = set()
        for version in self._datasets(project_id):
            for row in self._parts.datasets.iter_rows(version.id):
                if row.content_digest not in seen:
                    seen.add(row.content_digest)
                    book.in_row(text_of(row))
        for line in self._lines(project_id):
            for test_set in self._parts.evaluation.list_test_sets(line.id):
                for _, text in self._open_cases(test_set.id):
                    book.in_case(text)
        return book

    def documents_with(self, project_id: str, spellings: Collection[str]) -> list[Document]:
        wanted = pattern(spellings)
        return [
            it
            for it in self._documents(project_id)
            if wanted.search(f"{it.name}\n{self._text(it)}") is not None
        ]

    def copies_of(self, project_id: str, document_ids: Collection[str]) -> list[Document]:
        """Documents of the same project with exactly the same content at another place."""
        known = documents_now(self._parts.sources, list(document_ids))
        there = {
            place.document_id
            for document in known.values()
            if document is not None
            for place in document.also_at
        }
        found = documents_now(self._parts.sources, sorted(there - set(document_ids)))
        return [it for it in found.values() if it is not None and it.project_id == project_id]

    # Everything that they touched

    def find(self, subject: Subject) -> Found:
        lines = {it.id: it for it in self._lines(subject.project_id)}
        traced = self._traced(subject)
        gone = {
            id: node
            for id, node in traced[NodeKind.DATASET_VERSION].items()
            if self._is_deleted(id)
        }
        rows: dict[str, _Rows] = {}
        why: dict[str, str] = {}
        versions = {it.id: it for line_id in lines for it in self._versions(line_id)}
        is_first = True
        while True:
            known = set(why)
            wanted = RowFilter(subject, [versions[id] for id in known])
            for dataset in self._datasets_to_read(subject, wanted, only_students=not is_first):
                found = self._read(dataset, wanted)
                if found.ids:
                    rows[dataset.id] = found
            self._follow(versions, rows, gone, why)
            for id in traced[NodeKind.VERSION]:
                if id in versions:
                    why.setdefault(id, "It was made from the documents.")
            is_first = False
            if set(why) == known:  # nobody else can have learned from a new one
                break
        items = [
            *self._document_items(subject),
            *self._dataset_items(rows, gone),
            *self._version_items(versions, why, lines),
            *self.test_sets(subject),
        ]
        return Found(
            items=(*items, *self._copies(subject.project_id, items)),
            notes=tuple(self._notes(subject, lines.values(), {*rows, *gone})),
        )

    def _traced(self, subject: Subject) -> dict[NodeKind, dict[str, TraceNode]]:
        """The registry keeps the links of a dataset version also after it was deleted."""
        found: dict[NodeKind, dict[str, TraceNode]] = {
            NodeKind.DATASET_VERSION: {},
            NodeKind.VERSION: {},
        }
        for id in subject.document_ids:
            cursor = None
            while True:
                try:
                    page = self._parts.registry.trace(
                        id,
                        Direction.FORWARD,
                        kind=NodeKind.DOCUMENT,
                        only=tuple(found),
                        cursor=cursor,
                        limit=MAX_LIMIT,
                    )
                except RegistryError:  # nothing was made from it
                    break
                for node in page.nodes:
                    found[node.kind][node.id] = node
                cursor = page.next_cursor
                if cursor is None:
                    break
        return found

    def _datasets_to_read(
        self, subject: Subject, wanted: RowFilter, *, only_students: bool
    ) -> Iterator[DatasetVersion]:
        """A name can stand in every row. A document or a teacher is known without reading them."""
        uses = {
            use.version_id
            for id in subject.document_ids
            for use in self._parts.datasets.document_uses(id)
        }
        for version in self._datasets(subject.project_id):
            by_teacher = any(wanted.is_teacher(it) for it in version.teachers)
            if by_teacher or (not only_students and (subject.spellings or version.id in uses)):
                yield version

    def _read(self, version: DatasetVersion, wanted: RowFilter) -> _Rows:
        found = _Rows(version)
        for row in self._parts.datasets.iter_rows(version.id):
            if wanted.is_from_documents(row):
                found.from_documents += 1
            elif wanted.is_by_teacher(row):
                found.from_teacher += 1
            elif wanted.has_name(row):
                found.with_name += 1
            else:
                continue
            found.ids.add(row.row_id)
        return found

    @staticmethod
    def _follow(
        versions: dict[str, Version],
        rows: dict[str, _Rows],
        gone: dict[str, TraceNode],
        why: dict[str, str],
    ) -> None:
        """Adds each version that learned from these rows, or went on from one that did."""
        grows = True
        while grows:
            grows = False
            for version in versions.values():
                if version.id in why:
                    continue
                own = [it for ref in version.datasets if (it := rows.get(ref.dataset_version_id))]
                if own:
                    is_student = any(it.from_teacher for it in own) and not any(
                        it.from_documents or it.with_name for it in own
                    )
                    names = ", ".join(_dataset_name(it.version) for it in own)
                    why[version.id] = (
                        f"It learned from an affected model, with {names}."
                        if is_student
                        else f"It was trained on {names}."
                    )
                elif past := [
                    gone[ref.dataset_version_id].label
                    for ref in version.datasets
                    if ref.dataset_version_id in gone
                ]:
                    why[version.id] = (
                        f"It was trained on {', '.join(past)}. That was deleted before."
                    )
                elif version.parent_version_id in why:
                    parent = versions[version.parent_version_id or ""]
                    why[version.id] = f"It went on from {parent.name}."
                else:
                    continue
                grows = True

    # What the lists say

    def _document_items(self, subject: Subject) -> Iterator[TouchedItem]:
        for id, document in documents_now(self._parts.sources, subject.document_ids).items():
            if document is None:
                yield TouchedItem(
                    kind=TouchedKind.DOCUMENT, id=id, name=id, why="It was withdrawn.", is_gone=True
                )
                continue
            yield TouchedItem(
                kind=TouchedKind.DOCUMENT,
                id=id,
                name=document.name,
                why="The name of the person is in it."
                if subject.spellings
                else "It was withdrawn.",
                status=document.state,
                is_gone=document.state is DocumentState.EXCLUDED and not self._text(document),
                held=self.hold(subject.project_id, id),
                digest=document.digest,
                since=document.last_seen_at,
            )

    def _dataset_items(
        self, rows: dict[str, _Rows], gone: dict[str, TraceNode]
    ) -> Iterator[TouchedItem]:
        for found in rows.values():
            version = found.version
            yield TouchedItem(
                kind=TouchedKind.DATASET,
                id=version.id,
                name=_dataset_name(version),
                why=found.why(),
                line_id=version.line_id,
                count=len(found.ids),
                total=version.row_count,
                status=version.state,
                held=self.hold(version.project_id, version.id),
                digest=version.digest,
                since=version.frozen_at or version.created_at,
            )
        for id, node in gone.items():
            yield TouchedItem(
                kind=TouchedKind.DATASET,
                id=id,
                name=node.label,
                why="It had rows made from the documents. It was deleted before.",
                is_gone=True,
                digest=node.digest,
            )

    def _version_items(
        self, versions: dict[str, Version], why: dict[str, str], lines: dict[str, ModelLine]
    ) -> Iterator[TouchedItem]:
        for id, reason in why.items():
            version = versions[id]
            yield TouchedItem(
                kind=TouchedKind.VERSION,
                id=id,
                name=f"{lines[version.line_id].name}, {version.name}",
                why=reason,
                line_id=version.line_id,
                status=version.status,
                is_in_service=version.status in IN_SERVICE,
                is_gone=version.health is Health.DELETED,
                held=self.hold(version.project_id, id),
                digest=next((file.digest for file in version.files), None),
                since=version.registered_at,
            )

    def test_sets(self, subject: Subject) -> Iterator[TouchedItem]:
        """Those with a case that has to go, in any of their versions, as they are now."""
        evaluation = self._parts.evaluation
        for line in self._lines(subject.project_id):
            sourced: Sequence[SourcedCase] = ()
            if subject.document_ids:
                sourced = evaluation.cases_from(line.id, subject.document_ids, earlier=True)
            named: Sequence[SourcedCase] = ()
            if subject.spellings:
                named = evaluation.cases_with(line.id, subject.spellings, reason=_LOOK)
                named = [it for it in named if it.is_blind or self._has_name(it, subject.spellings)]
            for test_set in evaluation.list_test_sets(line.id):
                from_documents = {it.key: it for it in sourced if it.test_set_id == test_set.id}
                with_name = {
                    it.key: it
                    for it in named
                    if it.test_set_id == test_set.id and it.key not in from_documents
                }
                cases = from_documents | with_name
                if not cases:
                    continue
                blind = _blind(cases)
                parts = [
                    f"{amount(count, noun)} {how}"
                    for count, noun, how in (
                        (
                            len(from_documents) - _blind(from_documents),
                            "case",
                            "made from the documents",
                        ),
                        (len(with_name) - _blind(with_name), "case", "with the name in the text"),
                        (_blind(from_documents), "blind case", "made from the documents"),
                        (
                            _blind(with_name),
                            "blind case",
                            "with the name, or with a longer word that begins with it",
                        ),
                    )
                    if count
                ]
                yield TouchedItem(
                    kind=TouchedKind.TEST_SET,
                    id=test_set.id,
                    name=test_set.name,
                    why=_sentence(parts),
                    line_id=line.id,
                    count=len(cases) - blind,
                    total=test_set.open_cases,
                    blind=blind,
                    keys=tuple(sorted(cases)),
                )

    def _has_name(self, case: SourcedCase, spellings: Collection[str]) -> bool:
        """`evaluation` also finds “Bergmann” for “Berg”. That is somebody else."""
        cases = self._open_cases(case.test_set_id, case.test_set_version)
        return any(key == case.key and pattern(spellings).search(text) for key, text in cases)

    def _copies(self, project_id: str, items: Sequence[TouchedItem]) -> Iterator[TouchedItem]:
        """The exports of these things, from the activity log. Older entries can be gone."""
        names = {it.id: it.name for it in items if it.kind is not TouchedKind.DOCUMENT}
        for action, what in _COPIES.items():
            wanted = AuditFilter(action=action, project_id=project_id)
            cursor = None
            while True:
                page = self._audit.search(wanted, cursor=cursor, limit=200)
                for entry in page.entries:
                    id: str | None = entry.object_id
                    if entry.object_type == "evaluation_run":
                        id = self._test_set_of(entry.object_id)
                    if id in names and _is_person(entry.actor):
                        yield TouchedItem(
                            kind=TouchedKind.COPY,
                            id=entry.id,
                            name=names[id],
                            why=f"{what}. {entry.actor.name} exported it.",
                            since=entry.at,
                        )
                cursor = page.next_cursor
                if cursor is None:
                    break

    def _test_set_of(self, run_id: str) -> str | None:
        try:
            return self._parts.evaluation.get_run(run_id).test_set_id
        except EvaluationError:
            return None

    def runs_on(
        self, project_id: str, dataset_version_id: str, *, but_not: Collection[str]
    ) -> list[Run]:
        """The training runs that learned from this version, except those of these model lines."""
        lines = [it for it in self._lines(project_id) if it.id not in but_not]
        return self._runs(lines, (dataset_version_id,))

    def _runs(self, lines: Collection[ModelLine], datasets: Collection[str]) -> list[Run]:
        return [
            run
            for line in lines
            for run in self._training.list_runs(line.id)
            if any(stage.dataset.version_id in datasets for stage in run.spec.stages)
        ]

    def _notes(
        self, subject: Subject, lines: Collection[ModelLine], datasets: Collection[str]
    ) -> Iterator[RemovalNote]:
        runs = len(self._runs(lines, datasets))
        if runs:
            yield RemovalNote(
                what="Training runs",
                why=f"{amount(runs, 'training run')} learned from these rows. Their copies of the "
                "rows and their checkpoints go with the dataset, but not the checkpoints of a model "
                "line that stays. The settings and the figures of the runs stay too, and hold no "
                "text.",
            )
        test_sets = [it for line in lines for it in self._parts.evaluation.list_test_sets(line.id)]
        if test_sets:
            yield RemovalNote(
                what="Test results",
                why="What models answered to other test cases was not searched.",
            )
        yield RemovalNote(
            what="Answers that are kept for a while",
            why="The app keeps answers of models for some time, so that the same question is not "
            "paid for twice. They were not searched.",
            days=_ANSWERS_STAY_DAYS,
        )
        if not subject.spellings:
            return
        if any(it.blind_cases for it in test_sets):
            yield RemovalNote(
                what="Blind test cases",
                why="Nobody may read them, so they were searched only for the spellings that "
                "somebody confirmed. One with another spelling can still be there.",
            )
        if test_sets:
            yield RemovalNote(
                what="Settings of tests",
                why="The rules of graders and the texts that a model may repeat in a leak test were "
                "not searched for the name.",
            )
        yield RemovalNote(
            what="Deleted datasets",
            why="Dataset versions that were deleted before cannot be searched for the name, so a "
            "model that was trained on one of them is not in this list.",
        )
        yield RemovalNote(
            what="Captured requests",
            why="The requests and answers of daily use were not searched for the name. The app "
            "removes personal data from them before it stores them.",
        )

    # Reading

    def _documents(self, project_id: str) -> Iterator[Document]:
        return iter_documents(self._parts.sources, DocumentFilter(project_id=project_id, states=()))

    def _text(self, document: Document) -> str:
        try:
            return self._parts.sources.get_text(document.id, allow_unchecked=True).text
        except SourcesError:
            return ""

    def _datasets(self, project_id: str) -> Sequence[DatasetVersion]:
        return self._parts.datasets.list_versions(project_id=project_id)

    def _is_deleted(self, dataset_version_id: str) -> bool:
        try:
            self._parts.datasets.get_version(dataset_version_id)
        except DatasetsError:
            return True
        return False

    def _lines(self, project_id: str) -> Sequence[ModelLine]:
        return self._projects.list_lines(project_id, include_archived=True)

    def _versions(self, line_id: str) -> Iterator[Version]:
        cursor = None
        while True:
            page = self._parts.registry.list_versions(line_id, cursor=cursor, limit=MAX_LIMIT)
            yield from page.items
            cursor = page.next_cursor
            if cursor is None:
                return

    def _open_cases(
        self, test_set_id: str, version: int | None = None
    ) -> Iterator[tuple[str, str]]:
        """The key and all texts of each case that may be shown."""
        lines = iter(self._parts.evaluation.export_test_set(test_set_id, version))
        next(lines, None)  # the head
        for line in lines:
            case = json.loads(line)
            yield str(case.get("key", "")), "\n".join(texts_in(case))

    def hold(self, project_id: str, object_id: str) -> str | None:
        try:
            self._security.retention.refuse_held(project_id=project_id, object_id=object_id)
        except UnderHoldError as error:
            return error.detail
        return None


def _blind(cases: Mapping[str, SourcedCase]) -> int:
    return sum(it.is_blind for it in cases.values())


def _is_person(actor: Actor) -> bool:
    return actor.kind is not ActorKind.SYSTEM


def _dataset_name(version: DatasetVersion) -> str:
    draft = ", a draft" if version.state is VersionState.DRAFT else ""
    return f"“{version.dataset_name}”, version {version.number}{draft}"


def _sentence(parts: Sequence[str]) -> str:
    joined = ", ".join(parts)
    return f"{joined[:1].upper()}{joined[1:]}." if joined else ""
