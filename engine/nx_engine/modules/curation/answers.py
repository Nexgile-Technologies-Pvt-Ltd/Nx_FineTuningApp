"""Looks for pairs about the same term whose answers cannot all be right (CUR-11)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

import sqlalchemy as sa

from nx_engine.contracts.datasets import DatasetRow, Datasets, RowKind, Split
from nx_engine.contracts.llm import CallContext, GenerateRequest
from nx_engine.core import db, registry
from nx_engine.core.errors import NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from .classification import Classification
from .concept_map import ConceptMaps
from .concepts.conflicts import (
    CONFLICTS_VERSION,
    Pair,
    alike,
    ask_whether_both,
    disagree,
)
from .coverage import Lines, TermsIn, actor, log, open_line, text_of
from .map_runs import Ask, no_model
from .models import MapConflictRow
from .runs import Progress

MOST_QUESTIONS = 5000
"""(proposed) Of one run. The two answers that are most alike come first."""


class ConflictState(StrEnum):
    OPEN = "open"
    BOTH_RIGHT = "both_right"
    """A person says that both answers are right."""


@dataclass(frozen=True, slots=True)
class Conflict:
    """With the two rows, when they are still as they were."""

    row: MapConflictRow
    term: str
    first: DatasetRow | None
    second: DatasetRow | None


class Answers:
    def __init__(
        self, concept_map: ConceptMaps, lines: Lines, classification: Classification
    ) -> None:
        self._map = concept_map
        self._lines = lines
        self._classification = classification

    def check(self, line_id: str) -> str:
        """Returns the model that compares the answers of this line, when it may do that now."""
        line = self._lines.row(line_id)
        if line.model_id is None:
            raise no_model()
        self._classification.check_model(line.project_id, line.model_id)
        return line.model_id

    def compare(self, line_id: str, progress: Progress) -> None:
        model_id = self.check(line_id)
        line = self._lines.row(line_id)
        version = self._lines.version(line)
        if version is None:
            return
        find = TermsIn(self._map.confirmed(line.project_id))
        about: defaultdict[str, list[Pair]] = defaultdict(list)
        for it in registry.get(Datasets).iter_rows(version.id):
            if it.split is Split.TRAIN and (pair := _pair(it)) is not None:
                for term_id in find(text_of(it)):
                    about[term_id].append(pair)
            progress.check()

        found: dict[tuple[int, int], tuple[float, str, tuple[Pair, Pair]]] = {}
        for term_id in sorted(about, key=lambda key: len(about[key])):
            for score, (one, other) in alike(about[term_id]):
                # Two answers can have several terms in common, and are asked about once.
                found.setdefault((one.position, other.position), (score, term_id, (one, other)))
            progress.check()
        chosen = sorted(found.values(), key=lambda it: -it[0])[:MOST_QUESTIONS]
        progress.counts["left_out"] += len(found) - len(chosen)
        progress.total += len(chosen)
        ask = Ask(line.project_id, model_id, progress, CONFLICTS_VERSION)

        def look(it: tuple[float, str, tuple[Pair, Pair]], context: CallContext) -> GenerateRequest:
            return ask_whether_both(it[2], ask.model_id, context)

        kept = [
            (term_id, both)
            for (_, term_id, both), answer in ask.each(chosen, look)
            if answer is not None and disagree(answer)
        ]
        self._save(line_id, version.id, kept, ask.model_name or ask.model_id, progress)

    @staticmethod
    def _save(
        line_id: str,
        version_id: str,
        found: Sequence[tuple[str, tuple[Pair, Pair]]],
        model: str,
        progress: Progress,
    ) -> None:
        table = MapConflictRow
        with db.session() as session:
            line = open_line(session, line_id)
            session.execute(
                sa.delete(table).where(table.line_id == line_id, table.state == ConflictState.OPEN)
            )
            # What a person said about two answers stays, also when they stand in a newer version.
            decided = {
                frozenset(it)
                for it in session.execute(
                    sa.select(table.first_digest, table.second_digest).where(
                        table.line_id == line_id
                    )
                )
            }
            new = [
                MapConflictRow(
                    id=new_id(),
                    project_id=line.project_id,
                    line_id=line_id,
                    term_id=term_id,
                    dataset_version_id=version_id,
                    first_position=one.position,
                    first_digest=one.digest,
                    second_position=other.position,
                    second_digest=other.digest,
                    model_id=model,
                    state=ConflictState.OPEN,
                    decided_by=None,
                    decided_at=None,
                    found_at=utc_now(),
                )
                for term_id, (one, other) in found
                if frozenset((one.digest, other.digest)) not in decided
            ]
            session.add_all(new)
            line.compared_at = utc_now()
            progress.counts["conflicts"] += len(new)
            log(
                session,
                line,
                "curation.map_answers_compared",
                {
                    "dataset_version_id": version_id,
                    "model_id": model,
                    "conflict_count": len(new),
                    "left_out": progress.counts["left_out"],
                },
            )

    def page(self, line_id: str, page: PageRequest) -> Page[Conflict]:
        """Those that nobody has decided about."""
        query = sa.select(MapConflictRow).where(
            MapConflictRow.line_id == line_id, MapConflictRow.state == ConflictState.OPEN
        )
        with db.read_session() as session:
            found = db.paginate(session, query, page, key=MapConflictRow.id)
        names = {
            it.id: it.label for it in self._map.confirmed(self._lines.row(line_id).project_id).terms
        }
        return Page(
            items=[
                Conflict(
                    it,
                    names.get(it.term_id, ""),
                    _row(it.dataset_version_id, it.first_position, it.first_digest),
                    _row(it.dataset_version_id, it.second_position, it.second_digest),
                )
                for it in found.items
            ],
            next_cursor=found.next_cursor,
        )

    def both_right(self, line_id: str, conflict_id: str) -> None:
        with db.session() as session:
            row = session.get(MapConflictRow, conflict_id)
            if row is None or row.line_id != line_id:
                raise NotFoundError(
                    "This finding is not there any more.",
                    next_step="Load the list again.",
                    code="curation.map_conflict_not_found",
                )
            row.state, row.decided_by, row.decided_at = (
                ConflictState.BOTH_RIGHT,
                actor(),
                utc_now(),
            )
            log(
                session,
                open_line(session, line_id),
                "curation.map_conflict_decided",
                {"conflict_id": row.id, "state": row.state},
            )


def question_and_answer(row: DatasetRow) -> tuple[str, str]:
    """The last question, and the right answer to it."""
    said = [it for it in (*row.messages, *row.chosen) if it.role != "system" and it.content]
    question = next((it.content for it in reversed(said) if it.role == "user"), "") or ""
    answer = next((it.content for it in reversed(said) if it.role == "assistant"), "") or ""
    return question, answer


def _pair(row: DatasetRow) -> Pair | None:
    question, answer = question_and_answer(row)
    if row.kind not in (RowKind.CHAT, RowKind.PREFERENCE) or not question or not answer:
        return None
    return Pair(row.position, row.content_digest, question, answer)


def _row(version_id: str, position: int, digest: str) -> DatasetRow | None:
    rows = registry.get(Datasets).iter_rows(version_id, after=position - 1)
    found = next(iter(rows), None)
    return found if found is not None and found.content_digest == digest else None
