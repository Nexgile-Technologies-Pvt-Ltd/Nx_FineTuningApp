"""Look for the answer to a question in all documents of the project (DAT-5).

A row that says "this is not in the documents" is wrong as soon as one document has the answer.
So the question is compared with every passage of the project (`search.py`), and a judge reads
the closest ones.

| The judge says | Result |
| --- | --- |
| Answered, or partly answered, with a sentence of a passage | failed, and the row is left out |
| Answered, but its sentence is in no passage | review |
| Not answered | passed |
| Not clear, no usable answer | unsure |
| Not asked | review: a person looks at the closest passages |

A document that comes in later can have the answer. The digest of all passages tells that, and the
question is then looked for again.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from typing import TYPE_CHECKING

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.curation import Chunk, ChunkNotFoundError
from nx_engine.contracts.datasets import CheckResult, ReviewState, RowPurpose
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.models import (
    MemberRecord,
    RowRecord,
    SearchRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.prompts import Answered
from nx_engine.modules.datasets.search import Index

if TYPE_CHECKING:
    from nx_engine.modules.datasets.runs import Job
    from nx_engine.modules.datasets.service import DatasetsService

# So many passages the judge reads for each question (proposed).
CLOSEST = 8


@dataclass(frozen=True, slots=True, kw_only=True)
class Place:
    """A passage that is close to the question."""

    chunk_id: str
    document_id: str
    document_name: str
    heading: str | None
    page: int | None
    # None when it is not stored any more.
    text: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SearchDetails:
    """Where the answer was looked for."""

    passages: int
    documents: int
    closest: tuple[Place, ...]
    searched_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Found:
    """The closest passages to one question, before they are saved."""

    digest: str
    passages: int
    documents: int
    # ID and text, the closest one first.
    closest: tuple[tuple[str, str], ...]


class Fingerprint:
    """Names a list of passages. It changes when one comes in, goes away or is cut again."""

    def __init__(self) -> None:
        self._digest = hashlib.sha256()
        self.passages = 0
        self._documents: set[str] = set()

    def add(self, chunk: Chunk) -> None:
        self._digest.update(chunk.id.encode() + b"\n")
        self._documents.add(chunk.document_id)
        self.passages += 1

    @property
    def documents(self) -> int:
        return len(self._documents)

    def digest(self) -> str:
        return self._digest.hexdigest()


def decide_answered(
    verdict: Answered | None, reason: str = "", *, has_sentence: bool = False
) -> tuple[CheckResult, str]:
    """See the table at the top. `verdict` is None when no judge was asked."""
    match verdict:
        case None:
            return (
                CheckResult.REVIEW,
                "No judge looked. A person has to say whether one of the closest passages answers "
                "the question.",
            )
        case Answered.ANSWERED | Answered.PARTLY if has_sentence:
            part = "a part of it" if verdict is Answered.PARTLY else "it"
            return CheckResult.FAILED, f"A document answers {part}. {reason}".strip()
        case Answered.ANSWERED | Answered.PARTLY:
            return (
                CheckResult.REVIEW,
                f"The judge found an answer, but its sentence is in no passage. {reason}".strip(),
            )
        case Answered.NOT_ANSWERED:
            return CheckResult.PASSED, reason or "None of the closest passages has the answer."
        case Answered.UNCLEAR:
            return CheckResult.UNSURE, reason or "The judge could not decide."


@dataclass(frozen=True, slots=True)
class _Searched:
    index: Index
    fingerprint: Fingerprint


class Lookup:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets
        # The passages of a project, as far as the questions of a run ask about them.
        self._open: dict[str, _Searched] = {}
        self._lock = threading.Lock()

    # For a run of the check

    def closest(
        self, session: Session, job: Job, rev: int, question: str, own: Sequence[str]
    ) -> Found:
        """The closest passages of the whole project. `own` names the passages that the question
        was written for, which are always among them."""
        searched = self._search(session, job)
        words = self._words(session, rev)
        hits = searched.index.nearest(self._query(question, words), CLOSEST, first=own)
        closest = []
        for hit in hits:
            try:
                closest.append((hit.name, self._datasets.curation.get_chunk(hit.name).text))
            except ChunkNotFoundError:
                continue
        return Found(
            digest=searched.fingerprint.digest(),
            passages=searched.fingerprint.passages,
            documents=searched.fingerprint.documents,
            closest=tuple(closest),
        )

    @staticmethod
    def _query(question: str, words: Sequence[str]) -> str:
        return "\n".join((question, *words))

    @staticmethod
    def _words(session: Session, rev: int) -> list[str]:
        found = session.get(SearchRecord, rev)
        words: list[str] = [] if found is None else json.loads(found.words)
        return words

    def _search(self, session: Session, job: Job) -> _Searched:
        """Read all passages of the project once for each run."""
        with self._lock:
            known = self._open.get(job.run_id)
        if known is not None:
            return known
        from nx_engine.modules.datasets.support import question_of

        m, r = MemberRecord, RowRecord
        found = session.execute(
            store.member_query().where(
                m.version_key == job.version_key, r.purpose == RowPurpose.NOT_IN_DOCUMENTS.value
            )
        ).all()
        queries = [
            self._query(question_of(row), self._words(session, item.rev))
            for part in batched(found, store.BATCH)
            for item, row in zip(part, store.load(session, part), strict=True)
        ]
        index, fingerprint = Index(queries), Fingerprint()
        for chunk in self._datasets.pairs.passages(job.project_id):
            index.add(chunk.id, chunk.text)
            fingerprint.add(chunk)
        searched = _Searched(index, fingerprint)
        with self._lock:
            self._open[job.run_id] = searched
        return searched

    def close(self, run_id: str) -> None:
        with self._lock:
            self._open.pop(run_id, None)

    def is_known(self, session: Session, rev: int, found: Found) -> bool:
        """The closest passages are the same as at the last search, so its result still counts."""
        last = session.get(SearchRecord, rev)
        return (
            last is not None
            and last.searched_at is not None
            and json.loads(last.closest) == [name for name, _ in found.closest]
        )

    def write(self, session: Session, rev: int, found: Found) -> None:
        record = session.get(SearchRecord, rev)
        if record is None:
            record = SearchRecord(rev=rev, words="[]", closest="[]")
            session.add(record)
        record.digest = found.digest
        record.passages, record.documents = found.passages, found.documents
        record.closest = json.dumps([name for name, _ in found.closest])
        record.searched_at = self._datasets.now()

    @staticmethod
    def copy(session: Session, old_rev: int, new_rev: int, *, same_text: bool) -> None:
        """Keep the words of the teacher when a person edits the row, and with the same text also
        where the answer was looked for."""
        old = session.get(SearchRecord, old_rev)
        if old is None:
            return
        record = SearchRecord(rev=new_rev, words=old.words, closest="[]")
        if same_text:
            record.closest, record.digest = old.closest, old.digest
            record.passages, record.documents = old.passages, old.documents
            record.searched_at = old.searched_at
        session.add(record)

    # What the screens show

    def details(self, session: Session, rev: int) -> SearchDetails | None:
        found = session.get(SearchRecord, rev)
        if found is None or found.searched_at is None:
            return None
        return SearchDetails(
            passages=found.passages,
            documents=found.documents,
            closest=tuple(self._place(chunk_id) for chunk_id in json.loads(found.closest)),
            searched_at=found.searched_at,
        )

    def _place(self, chunk_id: str) -> Place:
        try:
            chunk = self._datasets.curation.get_chunk(chunk_id)
        except ChunkNotFoundError:
            return Place(
                chunk_id=chunk_id,
                document_id="",
                document_name="A document that is not there any more",
                heading=None,
                page=None,
                text=None,
            )
        return Place(
            chunk_id=chunk_id,
            document_id=chunk.document_id,
            document_name=chunk.document_name,
            heading=" › ".join(chunk.heading_path) or None,
            page=chunk.position.first_page,
            text=chunk.text,
        )

    # When documents changed since

    def old(self, session: Session, version_key: int, digest: str) -> int:
        """Questions that were looked for in other passages than the ones there are now."""
        return (
            session.scalar(
                select(func.count())
                .select_from(MemberRecord)
                .join(SearchRecord, SearchRecord.rev == MemberRecord.rev)
                .where(
                    MemberRecord.version_key == version_key,
                    MemberRecord.left_out.is_(None),
                    MemberRecord.check != CheckResult.NOT_CHECKED.value,
                    SearchRecord.digest != digest,
                )
            )
            or 0
        )

    def forget_old(self, version_id: str) -> int:
        """Let the check look again for questions that were last looked for in other passages."""
        m = MemberRecord
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            if not self._datasets.mixes.counts(session, version.key).unanswered:
                return 0
        fingerprint = Fingerprint()
        for chunk in self._datasets.pairs.passages(dataset.project_id):
            fingerprint.add(chunk)
        digest = fingerprint.digest()
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            if not self.old(session, version.key, digest):
                return 0
            old = select(SearchRecord.rev).where(SearchRecord.digest != digest)
            count = store.rowcount(
                session.execute(
                    update(m)
                    .where(
                        m.version_key == version.key,
                        m.left_out.is_(None),
                        m.check != CheckResult.NOT_CHECKED.value,
                        m.rev.in_(old),
                    )
                    .values(check=CheckResult.NOT_CHECKED.value, support_key=None, kept=False)
                    .execution_options(synchronize_session=False)
                )
            )
            store.touch(session, version.key)
            self._datasets.audit.record(
                "datasets.questions_to_look_for_again",
                "dataset_version",
                version_id,
                {"row_count": count},
                project_id=dataset.project_id,
                session=session,
            )
            return count

    @staticmethod
    def unconfirmed(session: Session, version: VersionRecord) -> int:
        """Questions for which neither a judge nor a person said that no document answers them."""
        m, r = MemberRecord, RowRecord
        return (
            session.scalar(
                select(func.count())
                .select_from(m)
                .join(r, r.rev == m.rev)
                .where(
                    m.version_key == version.key,
                    m.left_out.is_(None),
                    r.purpose == RowPurpose.NOT_IN_DOCUMENTS.value,
                    m.check.not_in([CheckResult.PASSED.value, CheckResult.NOT_CHECKED.value]),
                    m.kept.is_(False),
                    m.review.not_in([ReviewState.ACCEPTED.value, ReviewState.EDITED.value]),
                )
            )
            or 0
        )
