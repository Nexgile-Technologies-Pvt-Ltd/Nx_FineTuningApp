"""Lets a model draft the concept map from the chunks (CUR-9, CUR-10).

There are three questions: what are the terms of this passage, how do they belong together, and does a word that
several passages explain mean one thing or two? The `llm` module keeps the answers, so a run that was stopped, or
one with more passages, asks only what is new.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import batched
from typing import Any

import sqlalchemy as sa

from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    CancelToken,
    GenerateRequest,
    Llm,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.errors import InvalidError

from . import settings
from .by_hand.replay import own_text
from .chunks import Chunks
from .classification import PURPOSE, Classification
from .concepts.ask import (
    MOST_MEANINGS,
    PROMPT_VERSION,
    Said,
    ask_for_links,
    ask_for_meanings,
    ask_for_terms,
    read_groups,
    read_links,
    read_terms,
)
from .concepts.draft import Draft, Passage, names_in, put_together
from .map_draft import save_draft
from .map_look import MapLook
from .models import ChunkRow, CutRow
from .runs import Progress

STEP = "concept_map"
PASSAGES = 200
"""(proposed) Enough for a first look at a line, and a few minutes with a small model on a graphics card."""
MOST_PASSAGES = 20_000
ROUND = 8


class MapSettingsNotValidError(InvalidError):
    code = "curation.map_settings_not_valid"


@dataclass(frozen=True, slots=True)
class MapSettings:
    model_id: str | None = None
    #: How many passages the model reads, spread over all documents.
    passages: int = PASSAGES


@dataclass(frozen=True, slots=True)
class MapPlan:
    """What a draft would do now."""

    chunks: int
    passages: int
    documents: int
    """The documents that these passages come from."""
    questions: int
    """At most this many. Some more follow for words that several passages explain."""


@dataclass(frozen=True, slots=True)
class _Read:
    chunk_id: str
    document_id: str
    heading: str
    text: str


class MapRuns:
    def __init__(self, chunks: Chunks, classification: Classification, look: MapLook) -> None:
        self._chunks = chunks
        self._classification = classification
        self._look = look

    # ---- Settings ------------------------------------------------------------------------

    def settings(self, project_id: str) -> MapSettings:
        """Until somebody chooses, the model that sorts the documents."""
        saved = settings.load(project_id, STEP)
        if "model_id" not in saved:
            saved["model_id"] = self._classification.settings(project_id).model_id
        return MapSettings(**saved)

    def save_settings(self, project_id: str, new: MapSettings) -> None:
        if not 1 <= new.passages <= MOST_PASSAGES:
            raise MapSettingsNotValidError(
                f"The number of passages must lie between 1 and {MOST_PASSAGES:,}.",
                next_step=f"Enter for example {PASSAGES}.",
            )
        if new.model_id is not None:
            self._classification.check_model(project_id, new.model_id)
        with db.session() as session:
            value = {"model_id": new.model_id, "passages": new.passages}
            settings.save(session, project_id, STEP, value, dict(value))

    def plan(self, project_id: str) -> MapPlan:
        cuts = list(self._chunks.today(project_id).fresh.values())
        chosen = spread(chunk_ids_of(cuts), self.settings(project_id).passages)
        return MapPlan(
            chunks=sum(cut.chunk_count for cut in cuts),
            passages=len(chosen),
            documents=len({document_id for document_id, _ in chosen}),
            questions=2 * len(chosen),
        )

    # ---- Draft ---------------------------------------------------------------------------

    def draft(self, project_id: str, progress: Progress) -> None:
        chosen = self.settings(project_id)
        if chosen.model_id is None:
            raise no_model()
        cuts = list(self._chunks.today(project_id).fresh.values())
        chunks = _read(spread(chunk_ids_of(cuts), chosen.passages))
        progress.total = 2 * len(chunks)
        ask = Ask(project_id, chosen.model_id, progress)

        def terms(it: _Read, context: CallContext) -> GenerateRequest:
            return ask_for_terms(it.text, it.heading, ask.model_id, context)

        found: list[tuple[_Read, Said]] = []
        for it, answer in ask.each(chunks, terms):
            if answer is None:
                progress.counts["no_answer"] += 1
                progress.step()  # Without terms there is no second question.
            else:
                found.append((it, read_terms(answer, it.text)))
        passages = [Passage(it.chunk_id, it.document_id, it.text, said) for it, said in found]
        headings = {it.chunk_id: it.heading for it in chunks}
        names = names_in(passages)
        progress.step(sum(len(names[it.chunk_id]) < 2 for it in passages))
        several = [it for it in passages if len(names[it.chunk_id]) > 1]

        def links(it: Passage, context: CallContext) -> GenerateRequest:
            heading = headings[it.chunk_id]
            return ask_for_links(it.text, heading, names[it.chunk_id], ask.model_id, context)

        said_links = {
            it.chunk_id: read_links(answer)
            for it, answer in ask.each(several, links)
            if answer is not None
        }
        passages = [
            replace(it, said=replace(it.said, links=said_links.get(it.chunk_id, ())))
            for it in passages
        ]
        draft = self._tell_apart(passages, ask)
        progress.check()
        with db.session() as session:
            counts = save_draft(session, project_id, draft, ask.model_name or ask.model_id)
            progress.counts.update(counts)
            registry.get(Security).audit.record(
                "curation.map_drafted",
                "concept_map",
                project_id,
                {
                    "model_id": ask.model_id,
                    "prompt_version": PROMPT_VERSION,
                    "passage_count": len(chunks),
                    "no_answer_count": progress.counts["no_answer"],
                    "new_count": counts["new"],
                    "gone_count": counts["gone"],
                },
                project_id=project_id,
                session=session,
            )
        progress.counts.update(self._look.look(project_id, progress))

    def look(self, project_id: str, progress: Progress) -> None:
        """Find every entry in the chunks again, without a model."""
        progress.counts.update(self._look.look(project_id, progress))

    @staticmethod
    def _tell_apart(passages: Sequence[Passage], ask: Ask) -> Draft:
        """Put the draft together twice: first to learn which words need a question, then with the answers."""
        open_words: dict[str, Sequence[str]] = {}

        def note(name: str, meanings: Sequence[str]) -> list[list[int]]:
            different = list(dict.fromkeys(filter(None, meanings)))
            if len(different) > 1:
                open_words[name] = different[:MOST_MEANINGS]
            return [list(range(len(meanings)))]

        draft = put_together(passages, note)
        if not open_words:
            return draft

        def meanings(it: tuple[str, Sequence[str]], context: CallContext) -> GenerateRequest:
            return ask_for_meanings(it[0], it[1], ask.model_id, context)

        ask.progress.total += len(open_words)
        groups = {
            name: read_groups(answer, len(texts))
            for (name, texts), answer in ask.each(list(open_words.items()), meanings)
            if answer is not None
        }

        def split(name: str, texts: Sequence[str]) -> list[list[int]]:
            said = groups.get(name) or [[]]
            place = {open_words[name][it]: at for at, some in enumerate(said) for it in some}
            # A passage without an explanation goes where most of them are, as most words have one meaning.
            largest = max(range(len(said)), key=lambda at: len(said[at]))
            found: defaultdict[int, list[int]] = defaultdict(list)
            for number, text in enumerate(texts):
                found[place.get(text, largest)].append(number)
            return list(found.values())

        return put_together(passages, split)


class Ask:
    """Asks one question for each item, some at a time, and counts what is done."""

    def __init__(
        self,
        project_id: str,
        model_id: str,
        progress: Progress,
        prompt_version: str = PROMPT_VERSION,
    ) -> None:
        self.model_id = model_id
        self.model_name = ""
        self.progress = progress
        self._context = CallContext(project_id=project_id, prompt_version=prompt_version)
        self._token = CancelToken()
        progress.on_stop(self._token.cancel)

    def each[Item](
        self, items: Sequence[Item], question: Callable[[Item, CallContext], GenerateRequest]
    ) -> list[tuple[Item, Mapping[str, Any] | None]]:
        """Nothing instead of an answer when the model could not give one for this item."""
        answers: list[tuple[Item, Mapping[str, Any] | None]] = []
        for some in batched(items, ROUND):
            self.progress.check()
            requests = [question(it, self._context) for it in some]
            results = dict(registry.get(Llm).generate_many(requests, PURPOSE, cancel=self._token))
            self.progress.check()
            for number, it in enumerate(some):
                result = results[number]
                if isinstance(result, CallRefusedError):
                    if not isinstance(result, TextTooLongError):
                        raise result
                    answers.append((it, None))
                    continue
                self.model_name = self.model_name or result.provenance.model_id
                fits = result.status is ResultStatus.COMPLETE and isinstance(result.data, Mapping)
                answers.append((it, result.data if fits else None))
            self.progress.step(len(some))
        return answers


def no_model() -> InvalidError:
    return InvalidError(
        "No model is chosen for the concept map.",
        next_step="Choose a model that runs on this computer.",
        code="curation.no_map_model",
    )


def chunk_ids_of(cuts: Sequence[CutRow]) -> dict[str, list[str]]:
    """The chunks in use of each document, in an order that has nothing to do with their place."""
    ids: dict[str, list[str]] = {}
    documents = {cut.id: cut.document_id for cut in cuts}
    with db.read_session() as session:
        for some in batched(sorted(documents), 500):
            for cut_id, chunk_id in session.execute(
                sa.select(ChunkRow.cut_id, ChunkRow.id)
                .where(ChunkRow.cut_id.in_(some), ChunkRow.in_use)
                .order_by(ChunkRow.id)
            ):
                ids.setdefault(documents[cut_id], []).append(chunk_id)
    return ids


def spread(ids: Mapping[str, Sequence[str]], most: int) -> list[tuple[str, str]]:
    """One chunk of every document, then a second one, and so on.

    The IDs are digests, so this is like drawing lots. A larger number has all of a smaller one,
    and the answers for those are there already.
    """
    order = sorted(ids, key=lambda document_id: ids[document_id][0])
    chosen: list[tuple[str, str]] = []
    turn = 0
    while len(chosen) < most:
        this_turn = [(key, ids[key][turn]) for key in order if turn < len(ids[key])]
        if not this_turn:
            break
        chosen += this_turn
        turn += 1
    return chosen[:most]


def _read(chosen: Sequence[tuple[str, str]]) -> list[_Read]:
    rows: dict[str, ChunkRow] = {}
    with db.read_session() as session:
        for some in batched((chunk_id for _, chunk_id in chosen), 500):
            for row in session.scalars(sa.select(ChunkRow).where(ChunkRow.id.in_(some))):
                rows[row.id] = row
    return [
        _Read(
            chunk_id, document_id, " > ".join(rows[chunk_id].heading_path), own_text(rows[chunk_id])
        )
        for document_id, chunk_id in chosen
        if chunk_id in rows
    ]
