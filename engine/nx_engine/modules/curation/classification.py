"""Sorts documents into categories, and holds back what is not clear (CUR-1, CUR-2).

A person decides before a folder rule, and a folder rule before the model. Every ready
document gets a row at the start of a run, so it always has a category or stands in the
review list, also when the model fails half way.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import batched

import sqlalchemy as sa
from sqlalchemy.orm import InstrumentedAttribute, Session

from nx_engine.contracts.catalogue import Catalogue, ModelEntry, ModelKind, ModelUse, Purpose
from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    CancelToken,
    GenerateRequest,
    GenerateResult,
    Llm,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    Sources,
    SourcesError,
    iter_documents,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError, RefusedError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from . import originals, settings
from .categories import Categories, CategoryNotFoundError, NewCategory, folder_category
from .classify.parts import Part, choose_parts
from .classify.prompt import PROMPT_VERSION, Answer, Choice, Verdict, ask, combine, read
from .classify.suggest import ask_for_categories, ask_to_join, read_categories
from .models import AssignmentRow, CategoryRow, LabelRow
from .rows import insert
from .runs import Progress
from .screening import DocumentHeldError, Screening

STEP = "classification"
SUGGESTIONS = "category_suggestions"

#: The model output decides which documents become training data. The licence gate checks
#: that like a teacher.
PURPOSE = Purpose.JUDGE_SHAPING

#: Tokens of one document that the model reads (proposed).
READ_TOKENS = 3000
#: Documents in one round of questions. After each round the answers are saved.
ROUND = 8
SUGGEST_FROM = 40

#: Point out a category that holds at least this share of all documents (proposed).
NEARLY_ALL = 0.9
FEWEST_TO_JUDGE = 10


class AssignmentStatus(StrEnum):
    ASSIGNED = "assigned"
    REVIEW = "review"


class DecidedBy(StrEnum):
    HAND = "hand"
    FOLDER = "folder"
    MODEL = "model"


class ReviewReason(StrEnum):
    NOT_ASKED = "not_asked"
    NO_MODEL = "no_model"
    NO_CATEGORY = "no_category"
    LOW_CONFIDENCE = "low_confidence"
    ON_HOLD = "on_hold"
    NO_ANSWER = "no_answer"
    NOT_READABLE = "not_readable"
    CATEGORY_SPLIT = "category_split"
    CATEGORY_REMOVED = "category_removed"


@dataclass(frozen=True, slots=True)
class ClassifySettings:
    #: A model on this computer. Without one, only hands and folder rules decide.
    model_id: str | None = None
    #: Answers below this go to the review list (0.7, proposed).
    limit: float = 0.7


@dataclass(frozen=True, slots=True)
class ModelChoice:
    model: ModelEntry
    allowed: bool
    reason: str
    next_step: str


@dataclass(frozen=True, slots=True)
class Hint:
    """Something about the category list that a person should look at."""

    kind: str
    category_id: str
    documents: int
    share: float


@dataclass(frozen=True, slots=True)
class Overview:
    by_category: Mapping[str, int]
    review: Mapping[str, int]
    #: Of those with a category: who decided.
    decided_by: Mapping[str, int]
    hints: tuple[Hint, ...]


@dataclass(frozen=True, slots=True)
class Usable:
    """A document that has a category and may go on."""

    category_id: str
    #: The model read this version. A newer one has to be sorted again. Empty when a
    #: person or a folder rule decided, because that holds for every version.
    only_version: int | None


@dataclass(frozen=True, slots=True)
class CategoryQuality:
    category_id: str
    #: Documents that a person put here, and how many of them the app put here too.
    labelled: int
    labelled_right: int
    #: Documents that the app put here, and how many of them a person put here too.
    answered: int
    answered_right: int


@dataclass(frozen=True, slots=True)
class Quality:
    """The answers of the app compared with the labels of a person."""

    labelled: int
    #: Labelled documents that the model was not asked about yet.
    without_answer: int
    right: int
    #: Only answers that reach the limit, so that no person looks at them.
    sure: int
    sure_right: int
    categories: tuple[CategoryQuality, ...]


class Classification:
    def __init__(self, screening: Screening, categories: Categories) -> None:
        self._screening = screening
        self._categories = categories

    # ---- Settings ----------------------------------------------------------------------

    def settings(self, project_id: str) -> ClassifySettings:
        return ClassifySettings(**settings.load(project_id, STEP))

    def models(self, project_id: str) -> list[ModelChoice]:
        """Models that run on this computer, each with the answer of the licence gate.

        Hosted models are left out: the documents would leave the computer.
        """
        catalogue = registry.get(Catalogue)
        choices = []
        for model in catalogue.list_models(project_id=project_id):
            if model.kind is ModelKind.HOSTED or model.use is not ModelUse.CHAT:
                continue
            decision = catalogue.licence_check(model.id, PURPOSE, project_id=project_id)
            choices.append(
                ModelChoice(model, decision.allowed, decision.reason, decision.next_step)
            )
        return choices

    def check_model(self, project_id: str, model_id: str) -> None:
        """Refuse a model that would send documents away, or that the licence gate forbids here."""
        choice = next((c for c in self.models(project_id) if c.model.id == model_id), None)
        if choice is None:
            raise InvalidError(
                "This model cannot sort documents on this computer.",
                next_step="Choose an open chat model from the catalogue. Hosted models are "
                "left out, because your documents would leave this computer.",
                code="curation.model_not_local",
            )
        if not choice.allowed:
            raise RefusedError(
                choice.reason, next_step=choice.next_step, code="curation.model_refused"
            )

    def save_settings(self, project_id: str, new: ClassifySettings) -> ClassifySettings:
        if not 0 <= new.limit <= 1:
            raise InvalidError(
                "The limit for low confidence must lie between 0 and 1.",
                next_step="Enter for example 0.7.",
                code="curation.limit_not_valid",
            )
        if new.model_id is not None:
            self.check_model(project_id, new.model_id)
        with db.session() as session:
            settings.save(
                session,
                project_id,
                STEP,
                {"model_id": new.model_id, "limit": new.limit},
                {"model_id": new.model_id, "limit": f"{new.limit:g}"},
            )
            # The limit applies to answers that are there already.
            rows = session.scalars(
                sa.select(AssignmentRow).where(
                    AssignmentRow.project_id == project_id,
                    AssignmentRow.first_category_id.is_not(None),
                    sa.or_(
                        AssignmentRow.decided_by == DecidedBy.MODEL,
                        AssignmentRow.review_reason == ReviewReason.LOW_CONFIDENCE,
                    ),
                )
            )
            for row in rows:
                _apply_answer(row, new.limit)
        return new

    # ---- Sort all documents ------------------------------------------------------------

    def run(self, project_id: str, progress: Progress) -> None:
        """Sort every document that no person has sorted."""
        chosen = self.settings(project_id)
        categories = self._categories.active(project_id)
        rules = {
            rule.folder.casefold(): rule.category_id
            for rule in self._categories.folder_rules(project_id)
        }
        documents = [
            replace(document, project_id=project_id)
            for document in iter_documents(
                registry.get(Sources), DocumentFilter(project_id=project_id)
            )
        ]
        progress.total = len(documents)
        self._note_present(project_id, [*documents, *originals.deleted(project_id).values()])
        labelled = self._labelled(project_id)
        choices = [Choice(row.id, row.name, row.description) for row in categories]

        waiting: list[tuple[Document, str]] = []
        for document in documents:
            by_folder = folder_category(document.folder, rules)
            row = self._settle(document, by_folder)
            decided = row.decided_by in (DecidedBy.HAND, DecidedBy.FOLDER)
            if decided and document.id not in labelled:
                progress.step()
                continue
            if chosen.model_id is None or not choices:
                if not decided:
                    self._put_aside(document, ReviewReason.NO_MODEL)
                progress.step()
                continue
            asked_with = self._asked_with(document, chosen.model_id, choices)
            if row.asked_with == asked_with:
                progress.step()
                continue
            waiting.append((document, asked_with))

        if chosen.model_id is not None:
            token = CancelToken()
            progress.on_stop(token.cancel)
            for group in batched(waiting, ROUND):
                progress.check()
                self._ask_group(group, chosen, choices, token, progress)
        self._count(project_id, progress)
        registry.get(Security).audit.record(
            "curation.documents_classified",
            "project",
            project_id,
            {
                "document_count": len(documents),
                "review_count": progress.counts[AssignmentStatus.REVIEW],
                "model_id": chosen.model_id,
            },
            project_id=project_id,
        )

    def _note_present(self, project_id: str, documents: Sequence[Document]) -> None:
        """Every document gets a row before anything can go wrong."""
        now = utc_now()
        with db.session() as session:
            session.execute(
                sa.update(AssignmentRow)
                .where(AssignmentRow.project_id == project_id)
                .values(present=False)
            )
            for group in batched(documents, 100):
                rows = [
                    {
                        "id": new_id(),
                        "project_id": project_id,
                        "document_id": document.id,
                        "document_version": document.version,
                        "present": True,
                        "status": AssignmentStatus.REVIEW,
                        "review_reason": ReviewReason.NOT_ASKED,
                        "updated_at": now,
                    }
                    for document in group
                ]
                session.execute(
                    insert(session, AssignmentRow)
                    .values(rows)
                    .on_conflict_do_update(index_elements=["document_id"], set_={"present": True})
                )

    def _settle(self, document: Document, by_folder: str | None) -> AssignmentRow:
        """Apply the folder rule, and take back what no longer holds."""
        with db.read_session() as session:
            row = _row_of(session, document.id)
        assert row is not None
        wanted: tuple[str, str | None, str | None, str | None]
        if row.decided_by == DecidedBy.HAND:
            wanted = (row.status, row.category_id, row.decided_by, row.review_reason)
        elif by_folder is not None:
            wanted = (AssignmentStatus.ASSIGNED, by_folder, DecidedBy.FOLDER, None)
        elif row.decided_by == DecidedBy.FOLDER or row.document_version != document.version:
            wanted = (AssignmentStatus.REVIEW, None, None, ReviewReason.NOT_ASKED)
        else:
            return row
        now = (row.status, row.category_id, row.decided_by, row.review_reason)
        if now == wanted and row.document_version == document.version:
            return row
        with db.session() as session:
            stored = session.get_one(AssignmentRow, row.id)
            stored.status, stored.category_id, stored.decided_by, stored.review_reason = wanted
            stored.document_version = document.version
            if wanted[2] is None:
                stored.asked_with = None
            stored.updated_at = utc_now()
        return stored

    def _asked_with(self, document: Document, model_id: str, choices: Sequence[Choice]) -> str:
        """Equal means that the model would get the same question."""
        content = [
            PROMPT_VERSION,
            READ_TOKENS,
            model_id,
            document.version,
            self._screening.redaction_version(document.project_id),
            [[choice.id, choice.name, choice.description] for choice in choices],
        ]
        return hashlib.sha256(json.dumps(content).encode()).hexdigest()[:24]

    def _ask_group(
        self,
        group: Sequence[tuple[Document, str]],
        chosen: ClassifySettings,
        choices: Sequence[Choice],
        token: CancelToken,
        progress: Progress,
    ) -> None:
        assert chosen.model_id is not None
        requests: list[GenerateRequest] = []
        asked: list[tuple[Document, str, tuple[Part, ...], list[tuple[int, int]]]] = []
        for document, asked_with in group:
            try:
                clean = self._screening.clean_document(document)
            except DocumentHeldError:
                self._put_aside(document, ReviewReason.ON_HOLD)
                progress.step()
                continue
            except SourcesError:
                self._put_aside(document, ReviewReason.NOT_READABLE)
                progress.step()
                continue
            parts = choose_parts(clean.redacted, clean.source.passages, READ_TOKENS)
            places = [clean.redacted.to_source(part.start, part.end) for part in parts]
            context = CallContext(project_id=document.project_id, prompt_version=PROMPT_VERSION)
            for turned in (False, True):
                requests.append(
                    ask(
                        parts,
                        clean.name,
                        choices,
                        model_id=chosen.model_id,
                        context=context,
                        turned=turned,
                    )
                )
            asked.append((document, asked_with, parts, places))

        results: dict[int, GenerateResult | CallRefusedError] = dict(
            registry.get(Llm).generate_many(requests, PURPOSE, cancel=token)
        )
        refused: CallRefusedError | None = None
        for number, (document, asked_with, parts, places) in enumerate(asked):
            pair = [results[number * 2], results[number * 2 + 1]]
            refusal = next((r for r in pair if isinstance(r, CallRefusedError)), None)
            if refusal is not None and not isinstance(refusal, TextTooLongError):
                refused = refused or refusal
                continue
            answers = [_answer(result, choices, len(parts)) for result in pair]
            if token.cancelled:
                break
            if answers[0] is None or answers[1] is None:
                self._put_aside(document, ReviewReason.NO_ANSWER)
            else:
                result = pair[0]
                assert isinstance(result, GenerateResult)
                self._save(
                    document, combine(answers[0], answers[1]), places, asked_with, chosen, result
                )
            progress.step()
        if refused is not None:
            raise refused
        progress.check()

    def _save(
        self,
        document: Document,
        verdict: Verdict,
        places: Sequence[tuple[int, int]],
        asked_with: str,
        chosen: ClassifySettings,
        result: GenerateResult,
    ) -> None:
        with db.session() as session:
            row = _row_of(session, document.id)
            assert row is not None
            known = set(
                session.scalars(
                    sa.select(CategoryRow.id).where(
                        CategoryRow.id.in_([verdict.first_id, verdict.second_id]),
                        CategoryRow.ended_at.is_(None),
                    )
                )
            )
            # Somebody may have removed a category while the model was thinking.
            row.first_category_id = verdict.first_id if verdict.first_id in known else None
            row.confidence = verdict.confidence
            row.second_category_id = verdict.second_id if verdict.second_id in known else None
            row.second_confidence = verdict.second_confidence if row.second_category_id else None
            row.reason = verdict.reason
            place = places[verdict.part] if verdict.part is not None else (None, None)
            row.evidence_start, row.evidence_end = place
            row.model_id = result.provenance.model_id
            row.model_version = result.provenance.model_version
            row.asked_with = asked_with
            row.document_version = document.version
            row.updated_at = utc_now()
            if row.decided_by not in (DecidedBy.HAND, DecidedBy.FOLDER):
                _apply_answer(row, chosen.limit)

    def _put_aside(self, document: Document, reason: ReviewReason) -> None:
        with db.session() as session:
            row = _row_of(session, document.id)
            assert row is not None
            if row.decided_by in (DecidedBy.HAND, DecidedBy.FOLDER):
                return
            older = (ReviewReason.CATEGORY_SPLIT, ReviewReason.CATEGORY_REMOVED)
            if reason is ReviewReason.NO_MODEL and row.review_reason in older:
                return  # that reason says more
            row.status, row.category_id, row.decided_by = AssignmentStatus.REVIEW, None, None
            row.review_reason = reason
            row.asked_with = None
            row.updated_at = utc_now()

    def _count(self, project_id: str, progress: Progress) -> None:
        with db.read_session() as session:
            counts = session.execute(
                sa.select(AssignmentRow.status, sa.func.count())
                .where(AssignmentRow.project_id == project_id, AssignmentRow.present)
                .group_by(AssignmentRow.status)
            )
            progress.counts.update({status: count for status, count in counts})

    # ---- Decisions by hand -------------------------------------------------------------

    def assign(self, project_id: str, document_ids: Sequence[str], category_id: str | None) -> int:
        """Put documents into a category by hand. Later runs never change that.

        Without a category the decision is taken back, and the answer of the model, when
        there is one, counts again.
        """
        limit = self.settings(project_id).limit
        sources = registry.get(Sources)
        documents = {document_id: sources.get_document(document_id) for document_id in document_ids}
        now = utc_now()
        with db.session() as session:
            if category_id is not None:
                category = session.get(CategoryRow, category_id)
                if (
                    category is None
                    or category.ended_at is not None
                    or category.project_id != project_id
                ):
                    raise CategoryNotFoundError
            for document_id, document in documents.items():
                row = _row_of(session, document_id)
                if row is None:
                    row = AssignmentRow(
                        id=new_id(),
                        project_id=project_id,
                        document_id=document_id,
                        document_version=document.version,
                        present=True,
                    )
                    session.add(row)
                row.updated_at = now
                if category_id is not None:
                    row.status, row.category_id = AssignmentStatus.ASSIGNED, category_id
                    row.decided_by, row.review_reason = DecidedBy.HAND, None
                    row.document_version = document.version
                elif row.asked_with is not None:
                    _apply_answer(row, limit)
                else:
                    row.status, row.category_id, row.decided_by = (
                        AssignmentStatus.REVIEW,
                        None,
                        None,
                    )
                    row.review_reason = ReviewReason.NOT_ASKED
            registry.get(Security).audit.record(
                "curation.documents_assigned" if category_id else "curation.assignments_taken_back",
                "category",
                category_id or project_id,
                {
                    "document_count": len(documents),
                    "document_ids": ", ".join(list(documents)[:7]),
                },
                project_id=project_id,
                session=session,
            )
        return len(documents)

    # ---- Read --------------------------------------------------------------------------

    def documents(
        self,
        project_id: str,
        page: PageRequest,
        *,
        status: AssignmentStatus | None = None,
        category_id: str | None = None,
        reason: ReviewReason | None = None,
    ) -> Page[AssignmentRow]:
        query = sa.select(AssignmentRow).where(
            AssignmentRow.project_id == project_id, AssignmentRow.present
        )
        if status is not None:
            query = query.where(AssignmentRow.status == status)
        if category_id is not None:
            query = query.where(AssignmentRow.category_id == category_id)
        if reason is not None:
            query = query.where(AssignmentRow.review_reason == reason)
        with db.read_session() as session:
            return db.paginate(session, query, page, key=AssignmentRow.id)

    def get(self, document_id: str) -> AssignmentRow:
        with db.read_session() as session:
            row = _row_of(session, document_id)
        if row is None:
            raise NotFoundError(
                "This document was not sorted yet.",
                next_step="Start sorting all documents first.",
                code="curation.assignment_not_found",
            )
        return row

    def usable(
        self, project_id: str, document_ids: Sequence[str] | None = None
    ) -> dict[str, Usable]:
        """The documents that may go on, each with its category. Everything else waits."""
        query = sa.select(AssignmentRow).where(
            AssignmentRow.project_id == project_id,
            AssignmentRow.present,
            AssignmentRow.status == AssignmentStatus.ASSIGNED,
        )
        if document_ids is not None:
            query = query.where(AssignmentRow.document_id.in_(document_ids))
        with db.read_session() as session:
            rows = session.scalars(query)
            return {
                row.document_id: Usable(
                    row.category_id,
                    row.document_version if row.decided_by == DecidedBy.MODEL else None,
                )
                for row in rows
                if row.category_id is not None
            }

    def overview(self, project_id: str) -> Overview:
        here = (AssignmentRow.project_id == project_id) & AssignmentRow.present

        def count(column: InstrumentedAttribute[str | None]) -> dict[str, int]:
            query = sa.select(column, sa.func.count()).where(here, column.is_not(None))
            return {name: n for name, n in session.execute(query.group_by(column)) if name}

        with db.read_session() as session:
            by_category = count(AssignmentRow.category_id)
            review = count(AssignmentRow.review_reason)
            decided_by = count(AssignmentRow.decided_by)
        total = sum(by_category.values())
        hints = []
        for category in self._categories.active(project_id):
            documents = by_category.get(category.id, 0)
            share = documents / total if total else 0.0
            if total > 0 and documents == 0:
                hints.append(Hint("empty", category.id, 0, 0.0))
            elif total >= FEWEST_TO_JUDGE and share >= NEARLY_ALL:
                hints.append(Hint("nearly_all", category.id, documents, share))
        return Overview(by_category, review, decided_by, tuple(hints))

    # ---- How often is the app right? ---------------------------------------------------

    def draw_labels(self, project_id: str, count: int, choose: random.Random) -> list[LabelRow]:
        """Choose documents by chance that a person sorts without seeing the answer.

        Only documents that no person has sorted are chosen. Those that somebody corrected
        are the hard ones, and would make the app look worse than it is.
        """
        with db.read_session() as session:
            taken = set(
                session.scalars(
                    sa.select(LabelRow.document_id).where(LabelRow.project_id == project_id)
                )
            )
            by_hand = set(
                session.scalars(
                    sa.select(AssignmentRow.document_id).where(
                        AssignmentRow.project_id == project_id,
                        AssignmentRow.decided_by == DecidedBy.HAND,
                    )
                )
            )
        free = [
            replace(document, project_id=project_id)
            for document in iter_documents(
                registry.get(Sources), DocumentFilter(project_id=project_id)
            )
            if document.id not in taken | by_hand
        ]
        choose.shuffle(free)
        chosen: list[str] = []
        for document in free:
            if len(chosen) == count:
                break
            try:
                self._screening.clean_document(document)
            except (DocumentHeldError, SourcesError):
                continue  # nobody may read it now
            chosen.append(document.id)
        if not chosen:
            raise ConflictError(
                "There is no document left to choose from.",
                next_step="Add documents in Sources, or label the ones that you have.",
                code="curation.no_documents_left",
            )
        now = utc_now()
        rows = [
            LabelRow(
                id=new_id(),
                project_id=project_id,
                document_id=document_id,
                category_id=None,
                created_at=now,
                labelled_at=None,
            )
            for document_id in chosen
        ]
        with db.session() as session:
            session.add_all(rows)
            registry.get(Security).audit.record(
                "curation.labels_drawn",
                "project",
                project_id,
                {"document_count": len(rows)},
                project_id=project_id,
                session=session,
            )
        return rows

    def labels(self, project_id: str, page: PageRequest) -> Page[LabelRow]:
        query = sa.select(LabelRow).where(LabelRow.project_id == project_id)
        with db.read_session() as session:
            return db.paginate(session, query, page, key=LabelRow.id)

    def label(self, label_id: str, category_id: str) -> LabelRow:
        """A person sorted this document. That also puts it into the category."""
        with db.read_session() as session:
            row = session.get(LabelRow, label_id)
        if row is None:
            raise NotFoundError(
                "This document is not in the sample any more.",
                next_step="Load the sample again.",
                code="curation.label_not_found",
            )
        self.assign(row.project_id, [row.document_id], category_id)
        with db.session() as session:
            stored = session.get_one(LabelRow, label_id)
            stored.category_id, stored.labelled_at = category_id, utc_now()
        return stored

    def quality(self, project_id: str) -> Quality:
        limit = self.settings(project_id).limit
        with db.read_session() as session:
            rows = session.execute(
                sa.select(
                    LabelRow.category_id,
                    AssignmentRow.first_category_id,
                    AssignmentRow.confidence,
                    AssignmentRow.asked_with,
                )
                .join(AssignmentRow, AssignmentRow.document_id == LabelRow.document_id)
                .where(LabelRow.project_id == project_id, LabelRow.category_id.is_not(None))
            ).all()
        labelled: Counter[str] = Counter()
        answered: Counter[str] = Counter()
        right: Counter[str] = Counter()
        without = sure = sure_right = 0
        for truth, answer, confidence, asked_with in rows:
            if asked_with is None or truth is None:
                without += 1
                continue
            labelled[truth] += 1
            if answer is not None:
                answered[answer] += 1
            right[truth] += answer == truth
            if answer is not None and confidence is not None and confidence >= limit:
                sure += 1
                sure_right += answer == truth
        return Quality(
            labelled=len(rows),
            without_answer=without,
            right=sum(right.values()),
            sure=sure,
            sure_right=sure_right,
            categories=tuple(
                CategoryQuality(
                    category_id=category_id,
                    labelled=labelled[category_id],
                    labelled_right=right[category_id],
                    answered=answered[category_id],
                    answered_right=right[category_id],
                )
                for category_id in sorted(set(labelled) | set(answered))
            ),
        )

    @staticmethod
    def _labelled(project_id: str) -> set[str]:
        with db.read_session() as session:
            return set(
                session.scalars(
                    sa.select(LabelRow.document_id).where(LabelRow.project_id == project_id)
                )
            )

    # ---- Suggest categories ------------------------------------------------------------

    def suggest(self, project_id: str, progress: Progress) -> None:
        """Ask the model for a list of categories that fits these documents."""
        chosen = self.settings(project_id)
        if chosen.model_id is None:
            raise ConflictError(
                "No model is chosen, so the app cannot suggest categories.",
                next_step="Choose a model, or take the folders as categories.",
                code="curation.no_model",
            )
        documents = [
            replace(document, project_id=project_id)
            for document in iter_documents(
                registry.get(Sources), DocumentFilter(project_id=project_id)
            )
        ]
        # The same documents give the same choice.
        chance = random.Random(",".join(document.id for document in documents))
        chosen_documents = chance.sample(documents, min(SUGGEST_FROM, len(documents)))
        progress.total = len(chosen_documents)
        token = CancelToken()
        progress.on_stop(token.cancel)
        texts: list[str] = []
        for document in chosen_documents:
            try:
                clean = self._screening.clean_document(document)
            except (DocumentHeldError, SourcesError):
                continue
            parts = choose_parts(clean.redacted, clean.source.passages, 250)
            texts.append(f"{clean.name}\n" + "\n".join(part.text for part in parts))
        context = CallContext(project_id=project_id, prompt_version=PROMPT_VERSION)
        groups = list(batched(texts, 10))
        requests = [ask_for_categories(group, chosen.model_id, context) for group in groups]
        found: list[NewCategory] = []
        results = registry.get(Llm).generate_many(requests, PURPOSE, cancel=token)
        for number, result in results:
            if isinstance(result, CallRefusedError):
                raise result
            found += read_categories(result)
            progress.step(len(groups[number]))
        if len(groups) > 1 and found:
            joined = registry.get(Llm).generate(
                ask_to_join(found, chosen.model_id, context), PURPOSE, cancel=token
            )
            found = read_categories(joined) or found
        progress.check()
        if not found:
            raise ConflictError(
                "The model did not suggest any category.",
                next_step="Try another model, or type the categories yourself.",
                code="curation.no_suggestion",
            )
        unique = {" ".join(item.name.split()).casefold(): item for item in reversed(found)}
        with db.session() as session:
            settings.save(
                session,
                project_id,
                SUGGESTIONS,
                {
                    "categories": [
                        {"name": item.name, "description": item.description}
                        for item in reversed(unique.values())
                    ]
                },
                {"category_count": len(unique), "model_id": chosen.model_id},
            )
        progress.counts["suggested"] = len(unique)

    @staticmethod
    def suggestions(project_id: str) -> list[NewCategory]:
        """What the model suggested last."""
        rows: Iterable[Mapping[str, str]] = settings.load(project_id, SUGGESTIONS).get(
            "categories", []
        )
        return [NewCategory(row["name"], row["description"]) for row in rows]


def _answer(
    result: GenerateResult | CallRefusedError, choices: Sequence[Choice], parts: int
) -> Answer | None:
    if isinstance(result, CallRefusedError) or result.status is not ResultStatus.COMPLETE:
        return None
    if not isinstance(result.data, Mapping):
        return None
    try:
        return read(result.data, choices, parts)
    except (KeyError, TypeError, ValueError):
        return None


def _apply_answer(row: AssignmentRow, limit: float) -> None:
    """Accept the answer of the model, or send the document to the review list."""
    if row.first_category_id is None:
        row.status, row.category_id, row.decided_by = AssignmentStatus.REVIEW, None, None
        row.review_reason = ReviewReason.NO_CATEGORY
    elif (row.confidence or 0.0) < limit:
        row.status, row.category_id, row.decided_by = AssignmentStatus.REVIEW, None, None
        row.review_reason = ReviewReason.LOW_CONFIDENCE
    else:
        row.status, row.category_id = AssignmentStatus.ASSIGNED, row.first_category_id
        row.decided_by, row.review_reason = DecidedBy.MODEL, None


def _row_of(session: Session, document_id: str) -> AssignmentRow | None:
    return session.scalar(sa.select(AssignmentRow).where(AssignmentRow.document_id == document_id))
