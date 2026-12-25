"""Takes texts out when a document is withdrawn or a person has to be forgotten (MON-9).

A prompt can hold a passage, or ask about a person, and the teacher repeats it in its answers. Only
the text goes. The place, the length, the cost and the digest stay, so that every report and every
number of a run keeps its meaning.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from datetime import datetime
from itertools import batched
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.distill import DistillError, DistilState, ForgottenTexts
from nx_engine.contracts.security import THE_APP, Actor, DataKind, Security, StoredItem
from nx_engine.contracts.sources import DocumentFilter, Sources, iter_documents
from nx_engine.core import db, registry

from .models import AnswerRow, PromptRow, PromptSetRow, RunRow

TAKEN_OUT = "This text was deleted, because its document or a person in it was removed."
"""Stands where the text was."""

_AT_ONCE = 500


class RunNeedsTextsError(DistillError):
    def __init__(self, run: RunRow) -> None:
        super().__init__(
            f"The distillation “{run.name}” still works with these texts.",
            code="distill.run_needs_texts",
            status=409,
            next_step="Wait for its end, or cancel it.",
        )


def forget_texts(
    project_id: str,
    document_ids: Collection[str],
    name: re.Pattern[str] | None,
    *,
    reason: str,
    actor: Actor | None,
) -> ForgottenTexts:
    documents = frozenset(document_ids)
    with db.session() as session:
        prompts: dict[int, tuple[str, int]] = {}
        places: dict[str, set[int]] = {}
        for prompt in _prompts(session, project_id):
            if _is_from(prompt.citations, documents) or _has(name, _contents(prompt.messages)):
                prompts[prompt.key] = (prompt.set_id, prompt.position)
                places.setdefault(prompt.set_id, set()).add(prompt.position)
        answers: list[int] = []
        touched: dict[str, RunRow] = {}
        runs = session.scalars(sa.select(RunRow).where(RunRow.project_id == project_id)).all()
        for run in runs:
            asked = places.get(run.prompt_set_id, set())
            if asked:
                touched[run.id] = run
            if not asked and name is None:
                continue
            for answer in _answers(session, run.id):
                texts = (answer.text, answer.reasoning or "", answer.detail or "")
                if any(texts) and (answer.place in asked or _has(name, texts)):
                    answers.append(answer.key)
                    touched[run.id] = run
        for run in touched.values():
            if not DistilState(run.state).is_final:
                raise RunNeedsTextsError(run)
        if not prompts and not answers:
            return ForgottenTexts(prompts=0, answers=0)
        gone = [{"role": "user", "content": TAKEN_OUT}]
        for part in batched(prompts, _AT_ONCE):
            session.execute(
                sa.update(PromptRow)
                .where(PromptRow.key.in_(part))
                .values(messages=gone, citations=[], taken_out=True)
            )
        for set_id, those in places.items():
            session.execute(
                sa.update(PromptSetRow)
                .where(PromptSetRow.id == set_id)
                .values(taken_out=PromptSetRow.taken_out + len(those))
            )
        for keys in batched(answers, _AT_ONCE):
            session.execute(
                sa.update(AnswerRow)
                .where(AnswerRow.key.in_(keys))
                .values(text=TAKEN_OUT, reasoning=None, detail=None)
            )
        registry.get(Security).audit.record(
            "distill.texts_deleted",
            "project",
            project_id,
            {"prompts": len(prompts), "answers": len(answers), "reason": reason[:300]},
            project_id=project_id,
            actor=actor,
            session=session,
        )
    return ForgottenTexts(prompts=len(prompts), answers=len(answers))


class PromptKeeper:
    """What `distill` deletes when a document goes, after a time limit or because somebody decided it
    (ADM-10, MON-9). The time begins when the app saw the document for the last time, as in `sources`."""

    module = "distill"
    kinds: Sequence[DataKind] = (DataKind.DOCUMENT,)

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return
        with db.read_session() as session:
            ours, needed = _documents(session, project_id)
        if not ours:
            return
        wanted = DocumentFilter(project_id=project_id, states=())
        for document in iter_documents(registry.get(Sources), wanted):
            # A run that still works needs its prompts. The next round takes these.
            if document.id in ours - needed and document.last_seen_at < moment:
                yield StoredItem(
                    kind=kind,
                    id=document.id,
                    name=document.name,
                    project_id=project_id,
                    since=document.last_seen_at,
                )

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        """Also with `although_in_use` a run that still works is not left without its prompts:
        somebody can cancel it, and then the texts go."""
        if item.project_id is not None:
            reason = "Its document was deleted."
            forget_texts(item.project_id, [item.id], None, reason=reason, actor=THE_APP)

    def left_of(self, item: StoredItem) -> Sequence[str]:
        if item.project_id is None:
            return ()
        only = frozenset({item.id})
        with db.read_session() as session:
            left = sum(_is_from(it.citations, only) for it in _prompts(session, item.project_id))
        return (
            [f"{left:,} {'prompt' if left == 1 else 'prompts'} of a distillation."] if left else ()
        )


def _documents(session: Session, project_id: str) -> tuple[set[str], set[str]]:
    """The documents behind the prompts of a project, and those that a run still works with."""
    runs = sa.select(RunRow.prompt_set_id, RunRow.state).where(RunRow.project_id == project_id)
    busy = {set_id for set_id, state in session.execute(runs) if not DistilState(state).is_final}
    every, needed = set[str](), set[str]()
    for prompt in _prompts(session, project_id):
        its = {citation["document_id"] for citation in prompt.citations}
        every |= its
        if prompt.set_id in busy:
            needed |= its
    return every, needed


def _prompts(session: Session, project_id: str) -> Iterator[PromptRow]:
    query = (
        sa.select(PromptRow)
        .join(PromptSetRow, PromptSetRow.id == PromptRow.set_id)
        .where(PromptSetRow.project_id == project_id, PromptRow.taken_out.is_(False))
    )
    yield from session.scalars(query.execution_options(yield_per=_AT_ONCE))


def _answers(session: Session, run_id: str) -> Iterator[AnswerRow]:
    query = sa.select(AnswerRow).where(AnswerRow.run_id == run_id, AnswerRow.text != TAKEN_OUT)
    yield from session.scalars(query.execution_options(yield_per=_AT_ONCE))


def _is_from(citations: Collection[Mapping[str, Any]], documents: frozenset[str]) -> bool:
    return any(citation["document_id"] in documents for citation in citations)


def _contents(messages: Collection[Mapping[str, Any]]) -> list[str]:
    return [str(message["content"]) for message in messages]


def _has(name: re.Pattern[str] | None, texts: Collection[str]) -> bool:
    return name is not None and any(name.search(text) for text in texts)
