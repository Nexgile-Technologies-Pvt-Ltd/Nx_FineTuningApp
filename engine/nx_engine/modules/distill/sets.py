"""Sets of prompts: made once from one source, cleaned, and never changed after that."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import batched
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.curation import (
    Chunk,
    ChunkFilter,
    ChunkFlag,
    ChunkNotFoundError,
    Curation,
)
from nx_engine.contracts.datasets import (
    Citation,
    Datasets,
    NewRow,
    RowKind,
    RowOrigin,
    Split,
    VersionState,
)
from nx_engine.contracts.datasets import Message as RowMessage
from nx_engine.contracts.distill import (
    Distillation,
    PromptChoice,
    PromptSetNotFoundError,
    same_category,
)
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import Document, DocumentFilter, Sources
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import MAX_PAGE_SIZE, utc_now

from .models import PromptRow, PromptSetRow
from .prompts import (
    Found,
    Prompt,
    PromptsError,
    PromptSource,
    WhyLeftOut,
    as_json,
    choose,
    digest_of,
    from_file,
    from_json,
    from_passage,
    from_row,
    shipped,
    without_repeats,
)

_ROWS_AT_ONCE = 1000


@dataclass(frozen=True, slots=True, kw_only=True)
class PromptSet:
    id: str
    project_id: str
    line_id: str
    name: str
    source: PromptSource
    details: Mapping[str, Any]
    digest: str
    count: int
    found: int
    left_out: Mapping[WhyLeftOut, int]
    problems: tuple[str, ...]
    passage_in_prompt: bool
    created_at: datetime
    taken_out: int = 0
    """So many lost their text, because a document or a person was removed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PassageGroup:
    category_id: str | None
    name: str | None
    passages: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Sizes:
    """What the estimate needs to know about the prompts that somebody chose."""

    count: int = 0
    tokens: int = 0
    longest_tokens: int = 0
    passage_tokens: int = 0
    longest_with_passage: int = 0

    @staticmethod
    def together(parts: Iterable[Sizes]) -> Sizes:
        found = list(parts)
        return Sizes(
            count=sum(one.count for one in found),
            tokens=sum(one.tokens for one in found),
            longest_tokens=max((one.longest_tokens for one in found), default=0),
            passage_tokens=sum(one.passage_tokens for one in found),
            longest_with_passage=max((one.longest_with_passage for one in found), default=0),
        )


class PromptSets:
    # --- make one -------------------------------------------------------------

    def add_file(self, *, line_id: str, name: str, file_name: str, content: bytes) -> PromptSet:
        found = from_file(file_name, content)
        return self._add(
            found,
            line_id=line_id,
            name=name,
            source=PromptSource.FILE,
            details={
                "file_name": file_name[:200],
                "file_digest": hashlib.sha256(content).hexdigest(),
            },
        )

    def add_dataset(self, *, line_id: str, name: str, version_id: str) -> PromptSet:
        """The questions of a dataset version. Its answers and its test rows are not used."""
        datasets = registry.get(Datasets)
        version = datasets.get_version(version_id)
        if version.project_id != registry.get(Projects).get_line(line_id).project_id:
            raise PromptsError(
                "This dataset belongs to another project.",
                code="distill.dataset_of_another_project",
                next_step="Choose a dataset of this project.",
            )
        if version.state is not VersionState.FROZEN:
            raise PromptsError(
                f"“{version.dataset_name}, version {version.number}” is still a draft, so its "
                "rows can change.",
                code="distill.dataset_not_frozen",
                next_step="Freeze the dataset version, then choose it here.",
            )
        hidden = registry.get(Evaluation).hidden_dataset_rows()
        found = Found()
        for row in datasets.iter_rows(version_id):
            if row.split is Split.TEST:
                found.left_out[WhyLeftOut.TEST_ROW] += 1
            elif row.row_id in hidden:
                found.left_out[WhyLeftOut.IN_TEST_DATA] += 1
            elif isinstance(prompt := from_row(row), Prompt):
                found.add(prompt)
            else:
                found.left_out[prompt] += 1
        return self._add(
            found,
            line_id=line_id,
            name=name,
            source=PromptSource.DATASET,
            details={
                "version_id": version_id,
                "dataset_name": version.dataset_name,
                "number": version.number,
            },
        )

    def add_passages(
        self,
        *,
        line_id: str,
        name: str,
        instruction: str,
        category_ids: Sequence[str] = (),
        document_ids: Sequence[str] = (),
    ) -> PromptSet:
        """The same instruction for each passage of the project, or for a part of them."""
        project_id = registry.get(Projects).get_line(line_id).project_id
        found = Found()
        documents: dict[str, Document] = {}
        for chunks in batched(self._chunks(project_id, category_ids, document_ids), MAX_PAGE_SIZE):
            self._look_up(documents, chunks)
            for chunk in chunks:
                citation = _citation(chunk, documents.get(chunk.document_id))
                found.add(from_passage(chunk, instruction, citation))
        return self._add(
            found,
            line_id=line_id,
            name=name,
            source=PromptSource.PASSAGES,
            details={
                "instruction": instruction,
                "category_ids": list(category_ids),
                "document_ids": list(document_ids),
            },
        )

    def add_general(self, *, line_id: str) -> PromptSet:
        """The general prompts that ship with the app, without those that a test set asks. A second
        call gives the set that is there already, unless a test set or the app has changed."""
        registry.get(Evaluation).add_general_set(line_id)  # Its questions are left out too.
        found, file_digest = shipped()
        prompts, _ = self._without_test_data(line_id, without_repeats(found.prompts)[0])
        digest = digest_of(prompts)
        for there in self.of_line(line_id):
            if (there.source, there.digest, there.taken_out) == (PromptSource.GENERAL, digest, 0):
                return there
        return self._add(
            found,
            line_id=line_id,
            name="General questions",
            source=PromptSource.GENERAL,
            details={"file_digest": file_digest},
        )

    def groups(self, project_id: str) -> list[PassageGroup]:
        """The passages of a project by category, those without a category last."""
        counts: Counter[tuple[str | None, str | None]] = Counter(
            (chunk.category_id, chunk.category_name) for chunk in self._chunks(project_id, (), ())
        )
        groups = [
            PassageGroup(category_id=key, name=name, passages=count)
            for (key, name), count in counts.items()
        ]
        return sorted(groups, key=lambda one: (one.category_id is None, one.name or ""))

    def _add(
        self,
        found: Found,
        *,
        line_id: str,
        name: str,
        source: PromptSource,
        details: Mapping[str, Any],
    ) -> PromptSet:
        line = registry.get(Projects).require_writable(line_id)
        total = len(found.prompts) + sum(found.left_out.values())
        prompts, repeated = without_repeats(found.prompts)
        prompts, in_test_data = self._without_test_data(line_id, prompts)
        left_out = found.left_out + Counter(
            {WhyLeftOut.REPEATED: repeated, WhyLeftOut.IN_TEST_DATA: in_test_data}
        )
        if not prompts:
            first = f" {found.problems[0]}" if found.problems else ""
            raise PromptsError(f"No prompt is left to use.{first}", code="distill.no_prompts")
        if source is PromptSource.DATASET:
            prompts = _with_passage_tokens(prompts)
        row = PromptSetRow(
            id=new_id(),
            project_id=line.project_id,
            line_id=line_id,
            name=name,
            source=source.value,
            details=dict(details),
            digest=digest_of(prompts),
            count=len(prompts),
            found=total,
            left_out={reason.value: count for reason, count in left_out.items() if count},
            problems=found.problems,
            passage_in_prompt=source is PromptSource.PASSAGES,
            created_at=utc_now(),
        )
        with db.session() as session:
            session.add(row)
            session.flush()
            for part in batched(enumerate(prompts), _ROWS_AT_ONCE):
                session.execute(
                    sa.insert(PromptRow),
                    [
                        {
                            "set_id": row.id,
                            "position": position,
                            "digest": prompt.digest,
                            "category": prompt.category,
                            "tokens": prompt.tokens,
                            "passage_tokens": prompt.passage_tokens,
                            **as_json(prompt),
                        }
                        for position, prompt in part
                    ],
                )
            registry.get(Security).audit.record(
                "distill.prompts_added",
                "prompt_set",
                row.id,
                {"source": source.value, "prompts": row.count, "left_out": total - row.count},
                project_id=line.project_id,
                session=session,
            )
            return _view(row)

    def _without_test_data(self, line_id: str, prompts: list[Prompt]) -> tuple[list[Prompt], int]:
        """Leave out what the test sets of the model line ask, near copies too."""
        hits = registry.get(Datasets).find_test_overlaps(
            line_id,
            [
                NewRow(
                    kind=RowKind.CHAT,
                    messages=as_row_messages(prompt),
                    origin=RowOrigin.IMPORT,
                    citations=prompt.citations,
                )
                for prompt in prompts
            ],
        )
        kept = [prompt for place, prompt in enumerate(prompts) if place not in hits]
        return kept, len(prompts) - len(kept)

    # --- passages -------------------------------------------------------------

    def _chunks(
        self, project_id: str, category_ids: Sequence[str], document_ids: Sequence[str]
    ) -> Iterator[Chunk]:
        cursor = None
        while True:
            page = registry.get(Curation).list_chunks(
                ChunkFilter(
                    project_id=project_id,
                    category_ids=tuple(category_ids),
                    document_ids=tuple(document_ids),
                    without_flags=(ChunkFlag.REDACTION_HARMS_TEXT,),
                    cursor=cursor,
                    limit=MAX_PAGE_SIZE,
                )
            )
            yield from page.items
            cursor = page.next_cursor
            if cursor is None:
                return

    @staticmethod
    def _look_up(known: dict[str, Document], chunks: Sequence[Chunk]) -> None:
        wanted = dict.fromkeys(c.document_id for c in chunks if c.document_id not in known)
        for part in batched(wanted, 50):
            page = registry.get(Sources).list_documents(
                DocumentFilter(document_ids=part, states=())
            )
            known |= {document.id: document for document in page.items}

    # --- read -----------------------------------------------------------------

    def get(self, set_id: str) -> PromptSet:
        with db.read_session() as session:
            return _view(self._row(session, set_id))

    def of_line(self, line_id: str) -> list[PromptSet]:
        """Newest first."""
        query = (
            sa.select(PromptSetRow)
            .where(PromptSetRow.line_id == line_id)
            .order_by(PromptSetRow.id.desc())
        )
        with db.read_session() as session:
            return [_view(row) for row in session.scalars(query)]

    def page(self, set_id: str, *, after: int | None, limit: int) -> list[tuple[int, Prompt]]:
        """Some prompts with their places, to look at."""
        with db.read_session() as session:
            self._row(session, set_id)
            query = sa.select(PromptRow).where(PromptRow.set_id == set_id)
            if after is not None:
                query = query.where(PromptRow.position > after)
            rows = session.scalars(query.order_by(PromptRow.position).limit(limit))
            return [(row.position, _prompt(row)) for row in rows]

    def at(self, set_id: str, places: Collection[int]) -> dict[int, Prompt]:
        """The prompts at some places."""
        found: dict[int, Prompt] = {}
        with db.read_session() as session:
            for part in batched(places, 500):
                query = sa.select(PromptRow).where(
                    PromptRow.set_id == set_id, PromptRow.position.in_(part)
                )
                found |= {row.position: _prompt(row) for row in session.scalars(query)}
        return found

    def find(self, choice: PromptChoice, line_id: str) -> PromptSet:
        """The prompts that a run file names. A file from another computer has another ID for the
        same prompts, so the digest decides."""
        for one in self.of_line(line_id):
            if one.digest == choice.digest.removeprefix("sha256:"):
                return one
        raise PromptSetNotFoundError(
            "This model line does not have the prompts that the run file names.",
            next_step="Add the same prompts to this model line, then try again.",
        )

    def chosen(self, set_id: str, use: int, seed: int, categories: Sequence[str] = ()) -> list[int]:
        """The places of the prompts that the teacher answers."""
        with db.read_session() as session:
            self._row(session, set_id)
            rows = session.execute(
                sa.select(PromptRow.position, PromptRow.digest, PromptRow.category)
                .where(PromptRow.set_id == set_id)
                .order_by(PromptRow.position)
            ).all()
        wanted = {same_category(name) for name in categories}
        able = [
            (place, digest)
            for place, digest, category in rows
            if not wanted or same_category(category or "") in wanted
        ]
        return [able[found][0] for found in choose([digest for _, digest in able], use, seed)]

    def categories(self, set_id: str) -> dict[str, int]:
        """The names of the categories in a set, with the number of their prompts."""
        query = (
            sa.select(PromptRow.category, sa.func.count())
            .where(PromptRow.set_id == set_id, PromptRow.category.is_not(None))
            .group_by(PromptRow.category)
        )
        with db.read_session() as session:
            return {name: count for name, count in session.execute(query) if name}

    def sizes(
        self,
        set_id: str,
        use: int,
        seed: int,
        categories: Sequence[str] = (),
        *,
        teacher_of: Callable[[str | None], str] = lambda _: "",
    ) -> dict[str, Sizes]:
        """Of the chosen prompts of each teacher. `teacher_of` gets a category."""
        places = set(self.chosen(set_id, use, seed, categories))
        query = sa.select(
            PromptRow.position, PromptRow.category, PromptRow.tokens, PromptRow.passage_tokens
        ).where(PromptRow.set_id == set_id)
        parts: dict[str, list[Sizes]] = {}
        with db.read_session() as session:
            for place, category, tokens, passage in session.execute(query):
                if place in places:
                    one = Sizes(
                        count=1,
                        tokens=tokens,
                        longest_tokens=tokens,
                        passage_tokens=passage,
                        longest_with_passage=tokens + passage,
                    )
                    parts.setdefault(teacher_of(category), []).append(one)
        return {teacher_id: Sizes.together(found) for teacher_id, found in parts.items()}

    def teacher_of_each(self, set_id: str, choice: Distillation) -> Callable[[int], str]:
        """The ID of the teacher for the prompt at a place."""
        if not choice.teachers:
            return lambda _: choice.teacher.id
        query = sa.select(PromptRow.position, PromptRow.category).where(PromptRow.set_id == set_id)
        with db.read_session() as session:
            categories = {place: category for place, category in session.execute(query)}
        teachers = {name: choice.teacher_for(name).id for name in set(categories.values())}
        return lambda place: teachers[categories[place]]

    @staticmethod
    def _row(session: Session, set_id: str) -> PromptSetRow:
        row = session.get(PromptSetRow, set_id)
        if row is None:
            raise PromptSetNotFoundError("These prompts do not exist any more.")
        return row


def as_row_messages(prompt: Prompt) -> tuple[RowMessage, ...]:
    return tuple(RowMessage(role=m.role, content=m.content) for m in prompt.messages)


def _view(row: PromptSetRow) -> PromptSet:
    return PromptSet(
        id=row.id,
        project_id=row.project_id,
        line_id=row.line_id,
        name=row.name,
        source=PromptSource(row.source),
        details=row.details,
        digest=row.digest,
        count=row.count,
        found=row.found,
        left_out={WhyLeftOut(reason): count for reason, count in row.left_out.items()},
        problems=tuple(row.problems),
        passage_in_prompt=row.passage_in_prompt,
        created_at=row.created_at,
        taken_out=row.taken_out,
    )


def _prompt(row: PromptRow) -> Prompt:
    return from_json(
        row.messages, row.citations, category=row.category, passage_tokens=row.passage_tokens
    )


def _with_passage_tokens(prompts: Sequence[Prompt]) -> list[Prompt]:
    """How long the passages are that the prompts cite. One that is gone counts as nothing."""
    curation = registry.get(Curation)
    tokens: dict[str, int] = {}
    for chunk_id in {citation.chunk_id for prompt in prompts for citation in prompt.citations}:
        try:
            tokens[chunk_id] = curation.get_chunk(chunk_id).token_count
        except ChunkNotFoundError:
            tokens[chunk_id] = 0
    return [
        replace(prompt, passage_tokens=sum(tokens[c.chunk_id] for c in prompt.citations))
        for prompt in prompts
    ]


def _citation(chunk: Chunk, document: Document | None) -> Citation:
    """Copy all names and digests, so that the trail still reads when the document is gone."""
    return Citation(
        chunk_id=chunk.id,
        chunk_digest=hashlib.sha256(chunk.text.encode("utf-8")).hexdigest(),
        document_id=chunk.document_id,
        document_name=chunk.document_name,
        document_version=chunk.document_version,
        document_digest="" if document is None else document.digest or "",
        folder="" if document is None else document.folder,
        page=chunk.position.first_page,
        last_page=chunk.position.last_page,
        heading=" › ".join(chunk.heading_path) or None,
    )
