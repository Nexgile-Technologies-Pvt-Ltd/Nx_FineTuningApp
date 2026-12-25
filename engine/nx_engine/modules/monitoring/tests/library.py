"""Made-up documents, their passages and the rows made from them, so that a test can change one
document and see what a refresh does with it. Everything here is sample data."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any

from nx_engine.contracts.datasets import (
    Citation,
    DatasetVersion,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    Split,
)
from nx_engine.contracts.registry import NodeKind, TraceNode
from nx_engine.contracts.sources import Document, DocumentState
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.datasets import (
    CHAT_VERSION_ID,
    SAMPLE_LINE_ID,
    SAMPLE_PROJECT_ID,
    FakeDatasets,
)
from nx_engine.fakes.registry import LIVE_VERSION_ID, FakeRegistry
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.monitoring.refresh_data import digest_of


class Library:
    """The twelve guides behind the live version. Each has ten passages, and one row for each."""

    def __init__(self, registry: FakeRegistry) -> None:
        self.sources = FakeSources(samples=False)
        self.curation = FakeCuration(())
        self.datasets = FakeDatasets()
        self.registry = registry
        self.helpers: Any = None
        """Has the calls that `curation` and `datasets` were asked for in #10 and #11."""
        self._later = self.first.frozen_at or self.first.created_at
        for number in range(1, 13):
            self.write(number, self.passages(number))
            node = TraceNode(
                kind=NodeKind.DOCUMENT,
                id=self.id_of(number),
                label=self.name_of(number),
                object_version="1",
            )
            registry._nodes[(node.kind, node.id)] = node
            for version in registry.versions.values():
                registry.link(node, registry._nodes[(NodeKind.RUN, version.run_id)])
        self.cut()

    @staticmethod
    def id_of(number: int) -> str:
        return f"01900000-0000-7000-8001-{number:012d}"

    @staticmethod
    def name_of(number: int) -> str:
        return f"Sample guide {number}.pdf"

    @staticmethod
    def passages(number: int, **changed: str) -> list[str]:
        """As `nx_engine.fakes.datasets` cites them. `p3="new text"` changes the third one."""
        texts = {f"p{it}": f"sample passage {number}.{it}" for it in range(1, 11)}
        return list((texts | changed).values())

    def write(self, number: int, passages: Sequence[str]) -> Document:
        """A new version of a guide comes from its source."""
        return self.sources.add(
            self.name_of(number),
            [Line(text) for text in passages],
            document_id=self.id_of(number),
            project_id=SAMPLE_PROJECT_ID,
            folder="/Sample/Claims",
        )

    def change(self, number: int, **changed: str) -> Document:
        return self.write(number, self.passages(number, **changed))

    def delete(self, number: int) -> None:
        self.sources.set_state(self.id_of(number), DocumentState.DELETED)

    def cut(self) -> None:
        """What `curation` does: it cuts the newest version of each document that is ready."""
        chunks = []
        for number in range(1, 13):
            document = self.sources.get_document(self.id_of(number))
            if document.state is not DocumentState.READY:
                continue
            text = self.sources.get_text(document.id)
            chunks += [
                make_chunk(
                    passage.text,
                    project_id=SAMPLE_PROJECT_ID,
                    document_id=document.id,
                    document_name=document.name,
                    document_version=str(document.version),
                    ordinal=place,
                )
                for place, passage in enumerate(text.passages)
            ]
        self.curation = FakeCuration(chunks)
        self.let_help(self.helpers)

    def let_help(self, helpers: Any) -> None:
        self.helpers = helpers
        if helpers is not None:
            vars(self.curation).update(bring_up_to_date=helpers.bring_up_to_date, work=helpers.work)
            vars(self.datasets).update(start_pairs=helpers.start_pairs, work=helpers.work)

    def add_rows(
        self,
        number: int,
        *passages: int,
        parent: str | None = None,
        split: Split = Split.TRAIN,
        answer: str = "Sample answer for the new passage",
    ) -> DatasetVersion:
        """A person writes a row for each of these passages, and freezes the dataset."""
        draft = self.datasets.create_draft(
            project_id=SAMPLE_PROJECT_ID,
            name=None if parent else "Sample: new rows",
            line_id=None if parent else SAMPLE_LINE_ID,
            parent_version_id=parent,
        )
        rows = self.new_rows(number, *passages, split=split, answer=answer)
        self.datasets.add_rows(draft.id, rows)
        return self.freeze_later(draft.id)

    def new_rows(
        self,
        number: int,
        *passages: int,
        split: Split = Split.TRAIN,
        answer: str = "Sample answer for the new passage",
    ) -> list[NewRow]:
        document = self.sources.get_document(self.id_of(number))
        texts = [it.text for it in self.sources.get_text(document.id).passages]
        return [
            NewRow(
                kind=RowKind.CHAT,
                messages=(
                    Message(role="user", content=f"Sample question about: {texts[it - 1]}"),
                    Message(role="assistant", content=f"{answer} {number}.{it}"),
                ),
                origin=RowOrigin.PERSON,
                category="Fire",
                split=split,
                citations=(cite(document, texts[it - 1], it),),
            )
            for it in passages
        ]

    def freeze_later(self, version_id: str) -> DatasetVersion:
        """The stand-in freezes everything at the same moment. Here the order matters."""
        frozen = self.datasets.freeze(version_id)
        self._later += timedelta(hours=1)
        self.datasets.versions[frozen.id] = replace(frozen, frozen_at=self._later)
        return self.datasets.versions[frozen.id]

    @property
    def first(self) -> DatasetVersion:
        """What the live version was trained on."""
        return self.datasets.get_version(CHAT_VERSION_ID)

    def learnt_from(self, *dataset_versions: str, version_id: str = LIVE_VERSION_ID) -> None:
        """The live version was trained on these."""
        version = self.registry.versions[version_id]
        one = version.datasets[0]
        self.registry.versions[version_id] = replace(
            version,
            datasets=tuple(replace(one, dataset_version_id=it) for it in dataset_versions),
        )


def cite(document: Document, text: str, page: int) -> Citation:
    return Citation(
        chunk_id=f"{document.id}-{document.version}-{page}",
        chunk_digest=digest_of(text),
        document_id=document.id,
        document_name=document.name,
        document_version=str(document.version),
        document_digest=document.digest or "",
        folder=document.folder,
        page=page,
    )
