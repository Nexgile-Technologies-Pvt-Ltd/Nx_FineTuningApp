"""A made-up travel policy and the test cases about it, so that a test can change one rule and see
which cases that touches. Everything here is sample data."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from nx_engine.contracts.curation import Chunk, SourcePosition
from nx_engine.contracts.evaluation import CasePassage, SourcedCase
from nx_engine.contracts.monitoring import CaseSuggestion, CaseWatch, SuggestionState
from nx_engine.contracts.sources import Document, DocumentState
from nx_engine.core.ids import new_id
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.datasets import SAMPLE_PROJECT_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.sources import Line
from nx_engine.modules.monitoring.cases import TestCases

from .support import World

POLICY = "Sample travel policy.pdf"
HANDBOOK = "Sample handbook.pdf"

FILING = (
    "You must file a claim within 30 days of the trip. "
    "A claim above EUR 5,000 needs the approval of the head of department. "
    "Receipts are kept for ten years."
)
TRAINS = "Travel by train is second class. A trip of more than 4 hours may be first class."
HOTELS = "Hotels cost up to 120 euros a night. In London the limit is 180 euros."
OFFICE = "The office opens at 7 in the morning. Visitors sign the list at the reception."

CASES = {
    "deadline": ("By when must I file a claim?", "Within 30 days of the trip.", FILING),
    "approval": ("Who approves a claim of 6,000 euros?", "The head of department.", FILING),
    "receipts": ("How long does the company keep receipts?", "For ten years.", FILING),
    "train": ("In which class do I travel by train?", "In second class.", TRAINS),
    "hotel": ("How much may a hotel in Vienna cost?", "Up to 120 euros a night.", HOTELS),
}


class Rules:
    """The service, the documents behind the test set, and the cases of it."""

    def __init__(self, path: Path) -> None:
        self.world = World(path)
        self.sources = self.world.library.sources
        self.evaluation = self.world.evaluation
        self.evaluation.sourced.clear()
        self.ids: dict[str, str] = {}
        self.keys: dict[str, str] = {}
        self.chunks: list[Chunk] = []
        self.older: dict[str, Chunk] = {}
        self.write(POLICY, [FILING, TRAINS, HOTELS])
        self.write(HANDBOOK, [OFFICE])
        self.cut()
        for name, (question, answer, passage) in CASES.items():
            self.add_case(name, question, answer, [(POLICY, passage)])

    @property
    def book(self) -> TestCases:
        return self.world.service.test_case_book

    # Documents

    def write(self, name: str, passages: Sequence[str]) -> Document:
        """A new version of a document, or a new document."""
        document = self.sources.add(
            name,
            [Line(text, page=page) for page, text in enumerate(passages, 1)],
            document_id=self.ids.get(name),
            project_id=SAMPLE_PROJECT_ID,
            folder="/Sample/Policies",
        )
        self.ids[name] = document.id
        return document

    def change(self, old: str, new: str) -> None:
        """The policy comes with this one change, and is cut."""
        passages = [FILING, TRAINS, HOTELS]
        assert sum(old in it for it in passages) == 1
        self.write(POLICY, [it.replace(old, new) for it in passages])
        self.cut()

    def delete(self, name: str) -> None:
        self.sources.set_state(self.ids[name], DocumentState.DELETED)

    def cut(self, *hidden: str) -> None:
        """What `curation` does. It takes these words out of the passages."""
        chunks: list[Chunk] = []
        for id in self.ids.values():
            document = self.sources.get_document(id)
            if document.state is not DocumentState.READY:
                continue
            for place, it in enumerate(self.sources.get_text(id).passages):
                text = it.text
                for number, word in enumerate(hidden, 1):
                    text = text.replace(word, f"[PERSON {number}]")
                chunks.append(
                    make_chunk(
                        text,
                        project_id=SAMPLE_PROJECT_ID,
                        document_id=id,
                        document_name=document.name,
                        document_version=str(document.version),
                        ordinal=place,
                        position=SourcePosition(it.start, it.end, place + 1, place + 1),
                        redactions={"person": len(hidden)} if text != it.text else {},
                    )
                )
        curation = FakeCuration(chunks)
        curation._by_id |= self.older  # an earlier passage stays readable
        self.older |= {it.id: it for it in chunks}
        self.chunks, self.world.library.curation = chunks, curation

    # Cases

    def add_case(
        self,
        name: str,
        question: str,
        answer: str,
        passages: Sequence[tuple[str, str]],
        *,
        is_blind: bool = False,
        is_critical: bool = False,
    ) -> SourcedCase:
        """Each passage with the name of its document."""
        case = SourcedCase(
            id=new_id(),
            key=new_id(),
            test_set_id=CLAIMS_TEST_SET_ID,
            test_set_version=self.evaluation.test_sets[CLAIMS_TEST_SET_ID].version,
            is_blind=is_blind,
            question=question,
            reference=answer,
            slice="Sample: Travel",
            critical=is_critical,
            passages=tuple(self._passage(document, text) for document, text in passages),
        )
        self.evaluation.sourced[case.key] = case
        self.keys[name] = case.key
        return case

    def _passage(self, name: str, text: str) -> CasePassage:
        document = self.sources.get_document(self.ids[name])
        chunk = next(
            (it for it in self.chunks if it.document_id == document.id and it.text == text), None
        )
        return CasePassage(
            document_id=document.id,
            document_version=str(document.version),
            chunk_id=None if chunk is None else chunk.id,
            text=text,
            document_name=document.name,
        )

    def case(self, name: str) -> SourcedCase:
        return self.evaluation.sourced[self.keys[name]]

    def hide(self, name: str) -> None:
        self.evaluation.sourced[self.keys[name]] = replace(self.case(name), is_blind=True)

    # What the app says

    def look(self) -> CaseWatch:
        line = self.world.projects.get_line(CLAIMS_LINE_ID)
        return self.book.look(line)

    def open(self) -> list[CaseSuggestion]:
        self.look()
        return self.now(SuggestionState.OPEN)

    def now(self, *states: SuggestionState) -> list[CaseSuggestion]:
        found = self.book.suggestions(CLAIMS_LINE_ID)
        return [it for it in found if not states or it.state in states]

    def names(self, found: Sequence[CaseSuggestion]) -> list[str]:
        """Of the cases. A new rule is called "new"."""
        by_key = {key: name for name, key in self.keys.items()}
        return [by_key.get(it.case_key or "", "new") for it in found]
