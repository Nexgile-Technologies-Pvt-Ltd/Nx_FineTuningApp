"""A made-up workspace with known links, so that a test can say exactly what a document or a person
touched. Everything here is sample data, also the name of the person.

    letter ──┬─ claims 1 ── v1 ── v3 (went on, only from the handbook)
             │     └─ claims 2 ── v2 (live)
             └─ old notes 1 (deleted) ── v5
    handbook ── rules 1 ── v4
    v2 is the teacher of: answers 1 ── s1 ── s2 (went on), in another model line
    handbook ── rules 1 ── s3
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from nx_engine.contracts.datasets import (
    DatasetVersion,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    TeacherRecord,
)
from nx_engine.contracts.evaluation import CasePassage, SourcedCase, TestSet
from nx_engine.contracts.registry import (
    DatasetRef,
    Health,
    NodeKind,
    TraceNode,
    Version,
    VersionStatus,
)
from nx_engine.contracts.security import THE_APP, Actor, ActorKind
from nx_engine.contracts.sources import Document, DocumentLocation
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, FakeEvaluation
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, FRAUD_LINE_ID, FakeProjects
from nx_engine.fakes.registry import FakeRegistry, sample_new_version
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.fakes.training import FakeTraining
from nx_engine.modules.monitoring.refresh_data import DataParts
from nx_engine.modules.monitoring.removal_data import RemovalData, Subject

from . import keepers
from .crowd import StoredRequests
from .library import cite

PERSON = "Anna Müller"
DANA = Actor(kind=ActorKind.USER, id="u-dana", name="Sample Dana")
LETTER_LINES = (
    "Letter of Anna Müller about claim 4711.",
    "Mrs Müller asks for 300 EUR for her bicycle.",
)
TARIFF_LINES = ("The tariff pays 500 EUR for a bicycle.",)
HANDBOOK_LINES = ("Every claim gets a number.", "A. Müller wrote this handbook.")


class Exam(FakeEvaluation):
    """Its open cases can be read with their texts."""

    def __init__(self) -> None:
        super().__init__()
        self.looks: list[tuple[tuple[str, ...], str]] = []
        """The texts and the reason of each search in blind cases."""

    def cases_with(
        self, line_id: str, texts: Collection[str], *, reason: str
    ) -> Sequence[SourcedCase]:
        self.looks.append((tuple(texts), reason))
        return super().cases_with(line_id, texts, reason=reason)

    def export_test_set(self, test_set_id: str, version: int | None = None) -> Iterator[str]:
        earlier = () if version is None else self.earlier.values()
        own = [it for it in (*self.sourced.values(), *earlier) if it.test_set_id == test_set_id]
        lines: list[dict[str, object]] = [{"format": "nx.test_set/v1"}]
        lines += [
            {"key": it.key, "question": it.question, "reference": it.reference}
            for it in own
            if not it.is_blind
        ]
        return iter([json.dumps(line) for line in lines])


class Estate:
    def __init__(self) -> None:
        self.projects = FakeProjects()
        self.sources = FakeSources(samples=False)
        self.datasets = FakeDatasets()
        for id in list(self.datasets.versions):
            del self.datasets.versions[id], self.datasets.rows[id]
        self.registry = FakeRegistry(samples=False)
        self.evaluation = Exam()
        self.evaluation.sourced.clear()
        self.security = FakeSecurity()
        keepers.register(self.security, self.sources, self.datasets, self.registry)
        self.training = FakeTraining()
        self.traces = StoredRequests()
        self.letter = self.document("Letter 4711.pdf", LETTER_LINES)
        self.tariff = self.document("Tariff.pdf", TARIFF_LINES)
        self.handbook = self.document("Handbook.pdf", HANDBOOK_LINES)
        self._make_models()
        self._make_cases()
        self._make_exports()

    @property
    def parts(self) -> DataParts:
        return DataParts(
            registry=self.registry,
            datasets=self.datasets,
            curation=FakeCuration(()),
            sources=self.sources,
            evaluation=self.evaluation,
        )

    @property
    def data(self) -> RemovalData:
        return RemovalData(
            self.parts,
            self.projects,
            self.training,
            self.security.audit,
            self.security,
            self.traces,
        )

    def subject(self, *documents: Document, spellings: tuple[str, ...] = ()) -> Subject:
        return Subject(
            project_id=CLAIMS_PROJECT_ID,
            document_ids=tuple(it.id for it in documents),
            spellings=spellings,
        )

    # Making it

    def document(self, name: str, lines: Sequence[str]) -> Document:
        number = len(self.sources._versions) + 1
        return self.sources.add(
            name,
            [Line(it) for it in lines],
            document_id=f"01900000-0000-7000-8041-{number:012d}",
            project_id=CLAIMS_PROJECT_ID,
        )

    def also_at(self, one: Document, other: Document) -> None:
        for a, b in ((one, other), (other, one)):
            place = DocumentLocation(
                document_id=b.id, source_id="s", source_name="Share", path=b.name
            )
            self.sources._versions[a.id] = [
                (replace(document, also_at=(place,)), text, method)
                for document, text, method in self.sources._versions[a.id]
            ]

    def row(
        self, question: str, *documents: Document, teacher: Version | None = None, answer: str = ""
    ) -> NewRow:
        return NewRow(
            kind=RowKind.CHAT,
            messages=(
                Message(role="user", content=question),
                Message(role="assistant", content=answer or f"Sample answer to: {question}"),
            ),
            origin=RowOrigin.PERSON if teacher is None else RowOrigin.TEACHER,
            citations=tuple(cite(it, f"passage of {it.name}", 1) for it in documents),
            teacher=None
            if teacher is None
            else TeacherRecord(
                model_id=teacher.base.model_id,
                provider="this computer",
                terms_version=None,
                prompt_version=None,
                model_version=f"sha256:{teacher.files[0].digest}",
            ),
        )

    def dataset(
        self, name: str, *rows: NewRow, parent: DatasetVersion | None = None, line_id: str
    ) -> DatasetVersion:
        draft = self.datasets.create_draft(
            project_id=CLAIMS_PROJECT_ID,
            name=None if parent else name,
            line_id=None if parent else line_id,
            parent_version_id=None if parent is None else parent.id,
        )
        self.datasets.add_rows(draft.id, rows)
        frozen = self.datasets.freeze(draft.id)
        for row in rows:
            for it in row.citations:
                self.registry.link(
                    TraceNode(kind=NodeKind.DOCUMENT, id=it.document_id, label=it.document_name),
                    TraceNode(kind=NodeKind.DATASET_VERSION, id=frozen.id, label=f"{name} 1"),
                )
        return frozen

    def version(
        self,
        run: str,
        *datasets: DatasetVersion,
        line_id: str = CLAIMS_LINE_ID,
        parent: Version | None = None,
        status: VersionStatus = VersionStatus.CANDIDATE,
    ) -> Version:
        new = replace(
            sample_new_version(run, line_id),
            teachers=(),
            datasets=tuple(
                DatasetRef(dataset_version_id=it.id, digest=it.digest or "") for it in datasets
            ),
            parent_version_id=None if parent is None else parent.id,
        )
        made = self.registry.register(new)
        self.registry.versions[made.id] = replace(made, status=status)
        return self.registry.versions[made.id]

    def _make_models(self) -> None:
        old = VersionStatus.ROLLBACK_TARGET
        claims, fraud = CLAIMS_LINE_ID, FRAUD_LINE_ID
        self.claims_1 = self.dataset(
            "Claims",
            self.row("What does the letter ask for?", self.letter),
            self.row("What does the tariff pay?", self.tariff),
            self.row("Is 300 EUR less than the tariff?", self.letter, self.tariff),
            line_id=claims,
        )
        self.claims_2 = self.dataset(
            "Claims",
            self.row("Who gets a number?", self.handbook),
            parent=self.claims_1,
            line_id=claims,
        )
        self.rules = self.dataset(
            "Rules", self.row("What gets a number?", self.handbook), line_id=claims
        )
        self.notes = self.dataset(
            "Old notes", self.row("Which claim is it?", self.letter), line_id=claims
        )
        self.v1 = self.version("v1", self.claims_1, status=old)
        self.v2 = self.version("v2", self.claims_2, status=VersionStatus.LIVE)
        self.v3 = self.version("v3", self.rules, parent=self.v1)
        self.v4 = self.version("v4", self.rules)
        self.v5 = self.version("v5", self.notes)
        self.datasets.delete_version(self.notes.id)
        self.answers = self.dataset(
            "Answers", self.row("Is there a number?", teacher=self.v2), line_id=fraud
        )
        self.typed = self.dataset(
            "Typed",
            self.row("Who called?", answer="It was Anna Müller."),
            self.row("Who paid?", answer="The insurer."),
            line_id=fraud,
        )
        self.s1 = self.version("s1", self.answers, line_id=fraud, status=VersionStatus.LIVE)
        self.s2 = self.version("s2", self.rules, line_id=fraud, parent=self.s1)
        self.s3 = self.version("s3", self.rules, line_id=fraud)
        self.s4 = self.version("s4", self.typed, line_id=fraud)

    def _make_cases(self) -> None:
        for number, (document, is_blind, question) in enumerate(
            (
                (self.letter, False, "How much does the letter ask for?"),
                (self.letter, True, "Which claim is it about?"),
                (self.tariff, False, "How much does the tariff pay?"),
                (self.handbook, False, "What did Müller, Anna write?"),
            )
        ):
            case = SourcedCase(
                id=f"01900000-0000-7000-8055-{number:012d}",
                key=f"case-{number}",
                test_set_id=CLAIMS_TEST_SET_ID,
                test_set_version=1,
                is_blind=is_blind,
                question=question,
                reference="Sample answer",
                slice="Sample: Motor",
                critical=False,
                passages=(
                    CasePassage(
                        document_id=document.id,
                        document_version="1",
                        text="Sample passage",
                        document_name=document.name,
                        page=1,
                    ),
                ),
            )
            self.evaluation.sourced[case.key] = case
        test_sets = self.evaluation.test_sets
        for id, it in list(test_sets.items()):
            is_claims = id == CLAIMS_TEST_SET_ID
            test_sets[id] = _with_cases(it, 3 if is_claims else 5, 1 if is_claims else 0)

    def _make_exports(self) -> None:
        for action, kind, it, actor in (
            ("datasets.version_exported", "dataset_version", self.claims_1.id, DANA),
            ("datasets.version_exported", "dataset_version", self.claims_2.id, THE_APP),
            ("datasets.version_exported", "dataset_version", self.rules.id, DANA),
            ("registry.version_exported", "model_version", self.v2.id, DANA),
            ("registry.version_registered", "model_version", self.v2.id, DANA),
        ):
            self.security.audit.record(action, kind, it, project_id=CLAIMS_PROJECT_ID, actor=actor)

    def delete_files_of(self, version: Version) -> None:
        self.registry.versions[version.id] = replace(
            version, health=Health.DELETED, health_reason="Deleted.", files=version.files
        )


def _with_cases(test_set: TestSet, count: int, blind: int) -> TestSet:
    return replace(test_set, open_cases=count, blind_cases=blind)


NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
