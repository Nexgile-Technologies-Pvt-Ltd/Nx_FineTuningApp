"""Finds documents that a newer version has replaced, and retires them when their owner says so.

A look at the documents stores what each one says about itself: from when it applies, where,
and which version it is. Nothing else is stored, so an answer of a person or a new day gives
another suggestion at once. A decision is a row that never changes. The newest one counts.

The document itself is never touched, and a retired one can be brought back (CUR-7).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from itertools import batched, pairwise
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased

from nx_engine.contracts.security import DetailValue, Security
from nx_engine.contracts.sources import (
    MAX_LIMIT,
    Document,
    DocumentFilter,
    PassageKind,
    Sources,
    SourcesError,
    iter_documents,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from . import originals, settings
from .copies.clusters import Pair, groups
from .duplicates import Duplicates
from .models import (
    DuplicatePairRow,
    VersionAnswerRow,
    VersionDecisionRow,
    VersionFactsRow,
    VersionLinkRow,
)
from .runs import Progress
from .screening import CleanDocument, DocumentHeldError, Screening
from .versions import order, reading, regions
from .versions.order import Judgement, Standing, VersionQuestionKind
from .versions.reading import DateProblem

REPORT = "versions_report"

_HEADINGS = (PassageKind.TITLE, PassageKind.HEADING)


class VersionDecisionKind(StrEnum):
    RETIRED = "retired"
    #: The owner said that it stays next to the others.
    KEPT = "kept"
    BROUGHT_BACK = "brought_back"


class DocumentVersionState(StrEnum):
    """What holds for a document today, with the decisions of its owner."""

    IN_FORCE = "in_force"
    STARTS_LATER = "starts_later"
    #: Suggestions. The document stays in use until its owner confirms them.
    REPLACED = "replaced"
    REPLACED_LATER = "replaced_later"
    ASK = "ask"
    KEPT = "kept"
    RETIRED = "retired"
    #: Confirmed, and still in use until the new version applies.
    RETIRES_LATER = "retires_later"


TO_CONFIRM = (DocumentVersionState.REPLACED, DocumentVersionState.REPLACED_LATER)
OUT_OF_USE = (DocumentVersionState.RETIRED, DocumentVersionState.RETIRES_LATER)


class FamilyFilter(StrEnum):
    #: Something is to confirm or to answer.
    OPEN = "open"
    RETIRED = "retired"
    ALL = "all"


class VersionsShownAreOldError(ConflictError):
    code = "curation.versions_shown_are_old"

    def __init__(self) -> None:
        super().__init__(
            "Something about these documents changed since they were shown, so nothing was retired.",
            next_step="Look at the documents again, and then confirm.",
        )


@dataclass(frozen=True, slots=True)
class Report:
    """What the last look at the documents did."""

    finished_at: str
    documents: int
    held: int
    not_readable: int


@dataclass(frozen=True, slots=True)
class Member:
    """One document of a family, as a person sees it."""

    document: Document
    #: What the app read. Empty when that was another version of the file.
    facts: VersionFactsRow | None
    answer: VersionAnswerRow | None
    #: Both of them together.
    version: order.Version
    judgement: Judgement
    #: The newest decision.
    decision: VersionDecisionRow | None
    state: DocumentVersionState

    @property
    def id(self) -> str:
        return self.document.id

    @property
    def successor_id(self) -> str | None:
        """The version that takes its place, by decision or as the app suggests."""
        if self.state in OUT_OF_USE and self.decision is not None:
            return self.decision.successor_id
        return self.judgement.successor_id


@dataclass(frozen=True, slots=True)
class Family:
    """Versions of one document, the oldest first."""

    members: tuple[Member, ...]

    @property
    def id(self) -> str:
        """Stays the same as long as its first document is there."""
        return min(member.id for member in self.members)

    @property
    def title(self) -> str:
        """The name of the newest one."""
        return self.members[-1].document.name

    def member(self, document_id: str | None) -> Member | None:
        return next((member for member in self.members if member.id == document_id), None)

    @property
    def place(self) -> tuple[str, str]:
        """Its place in the list. It does not move when a decision changes the others."""
        return self.title.casefold(), self.id

    def count(self, states: Collection[DocumentVersionState]) -> int:
        return sum(member.state in states for member in self.members)

    def matches(self, wanted: FamilyFilter) -> bool:
        if wanted is FamilyFilter.OPEN:
            return self.count((*TO_CONFIRM, DocumentVersionState.ASK)) > 0
        return wanted is FamilyFilter.ALL or self.count(OUT_OF_USE) > 0


def local_today() -> date:
    """The day where the app runs. A rule starts at midnight there, and not in UTC."""
    return utc_now().astimezone().date()


class OldVersions:
    def __init__(self, screening: Screening, duplicates: Duplicates) -> None:
        self._screening = screening
        self._duplicates = duplicates
        #: Tests set another day.
        self.today: Callable[[], date] = local_today

    # ---- Read the documents --------------------------------------------------------------

    def report(self, project_id: str) -> Report | None:
        value = settings.load(project_id, REPORT)
        return Report(**value) if value else None

    def read_all(self, project_id: str, progress: Progress) -> None:
        """Read every document that is new or has changed. This retires nothing."""
        redaction = self._screening.redaction_version(project_id)
        documents = [
            replace(document, project_id=project_id)
            for document in iter_documents(
                registry.get(Sources), DocumentFilter(project_id=project_id)
            )
        ]
        progress.total = len(documents)
        with db.read_session() as session:
            known = _read_before(session, project_id)
        stay = set(originals.deleted(project_id))
        for document in documents:
            if known.get(document.id) == (document.version, redaction, reading.READER):
                stay.add(document.id)
                progress.counts["kept"] += 1
            else:
                try:
                    self._read(document)
                except DocumentHeldError:
                    progress.counts["held"] += 1
                except SourcesError:
                    progress.counts["not_readable"] += 1
                else:
                    stay.add(document.id)
                    progress.counts["read"] += 1
            progress.step()
        report = Report(
            finished_at=utc_now().isoformat(),
            documents=progress.counts["kept"] + progress.counts["read"],
            held=progress.counts["held"],
            not_readable=progress.counts["not_readable"],
        )
        with db.session() as session:
            for some in batched(known.keys() - stay, 500):
                session.execute(
                    sa.delete(VersionFactsRow).where(VersionFactsRow.document_id.in_(some))
                )
            settings.save(
                session,
                project_id,
                REPORT,
                {
                    "finished_at": report.finished_at,
                    "documents": report.documents,
                    "held": report.held,
                    "not_readable": report.not_readable,
                },
                {"document_count": report.documents, "read_count": progress.counts["read"]},
            )

    def _read(self, document: Document) -> None:
        clean = self._screening.clean_document(document)
        title = _title(clean)
        facts = reading.read(
            clean.name,
            document.folder,
            title,
            clean.text,
            clean.languages[0] if clean.languages else None,
        )
        project_id = document.project_id
        # A name can hold the name of a customer. With the redacted one, the contracts of two
        # customers would look like two versions of one contract. So the key comes from the real
        # name, and only its digest is stored.
        with db.session() as session:
            session.merge(
                VersionFactsRow(
                    document_id=document.id,
                    project_id=project_id,
                    document_version=document.version,
                    redaction_version=clean.redaction_version,
                    reader=reading.READER,
                    name_digest=reading.digest_of(
                        project_id, reading.key_of(document.name, document.folder)
                    ),
                    title_digest=reading.digest_of(project_id, reading.title_key_of(title)),
                    text_digest=hashlib.sha256(clean.text.encode()).hexdigest()[:32],
                    effective_from=facts.effective_from,
                    date_problem=facts.date_problem,
                    date_quotes=list(facts.date_quotes),
                    version=facts.version,
                    version_quote=facts.version_quote,
                    regions=list(facts.regions),
                    region_quotes=list(facts.region_quotes),
                )
            )

    def not_read(self, project_id: str) -> int:
        """Documents that are new or have changed since the last look."""
        redaction = self._screening.redaction_version(project_id)
        with db.read_session() as session:
            known = _read_before(session, project_id)
        held = self._screening.held(project_id)
        return sum(
            known.get(document.id) != (document.version, redaction, reading.READER)
            for document in iter_documents(
                registry.get(Sources), DocumentFilter(project_id=project_id)
            )
            if document.id not in held
        )

    # ---- Families ------------------------------------------------------------------------

    def families(self, project_id: str, *, only_of: str | None = None) -> list[Family]:
        """Documents that are versions of each other, in the order of their names.

        With `only_of`, only the family of this document.
        """
        with db.read_session() as session:
            decisions = _newest_decisions(session, project_id)
            links = _links(session, project_id, self._duplicates.settings(project_id).near)
            by_hand = {
                document_id
                for pair in session.execute(
                    sa.select(VersionLinkRow.one_id, VersionLinkRow.two_id).where(
                        VersionLinkRow.project_id == project_id
                    )
                )
                for document_id in pair
            }
            links += [
                (row.document_id, row.successor_id or row.document_id) for row in decisions.values()
            ]
            found = groups(Pair(*link, False, None, None) for link in links)
            if only_of is not None:
                found = [members for members in found if only_of in members]
            wanted = [document_id for members in found for document_id in members]
            facts = _by_document(session, VersionFactsRow, wanted)
            answers = _by_document(session, VersionAnswerRow, wanted)
        there = self._in_use(project_id, wanted)
        today = self.today()
        families = []
        for members in found:
            documents = [there[key] for key in members if key in there]
            settled = any(key in by_hand or key in decisions for key in members)
            if not settled and not _has_signal(documents, facts, answers):
                continue
            family = _family(documents, facts, answers, decisions, today)
            if len(documents) > 1 or (family and family.count(OUT_OF_USE)):
                families.append(family)
        return sorted(families, key=lambda family: family.place)

    def _in_use(self, project_id: str, document_ids: Sequence[str]) -> dict[str, Document]:
        """Those that could give chunks. A copy that was removed is no version of anything."""
        found = dict(originals.deleted(project_id, document_ids))
        sources = registry.get(Sources)
        for some in batched(document_ids, MAX_LIMIT):
            wanted = DocumentFilter(project_id=project_id, document_ids=some)
            for document in iter_documents(sources, wanted):
                found.setdefault(document.id, replace(document, project_id=project_id))
        out = self._duplicates.removed(project_id) | self._screening.held(project_id)
        return {key: document for key, document in found.items() if key not in out}

    def family_of(self, project_id: str, document_id: str) -> Family:
        return self._find(project_id, document_id)[0]

    def _find(self, project_id: str, document_id: str) -> tuple[Family, Member]:
        for family in self.families(project_id, only_of=document_id):
            if member := family.member(document_id):
                return family, member
        raise NotFoundError(
            "This document has no other versions now.",
            next_step="Load the list again.",
            code="curation.version_not_found",
        )

    # ---- What a person says ---------------------------------------------------------------

    def answer(
        self,
        project_id: str,
        document_id: str,
        *,
        effective_from: date | None,
        version: str | None,
        typed_regions: Sequence[str] | None,
    ) -> None:
        """Say what the app could not read, or read wrongly. Empty means: as it was read."""
        document = _document(project_id, document_id)
        if effective_from is not None and not 1900 <= effective_from.year <= 2200:
            raise InvalidError(
                "This date is too far away.",
                next_step="Enter a day between 1900 and 2200.",
                code="curation.date_not_valid",
            )
        version = " ".join(version.split()) if version else None
        if version and not reading.order_of(version):
            raise InvalidError(
                "This version has no number, so nobody can compare it.",
                next_step="Enter a number such as 2 or 2.1, or leave it empty.",
                code="curation.version_not_valid",
            )
        areas = None if typed_regions is None else list(regions.read(typed_regions)) or None
        with db.session() as session:
            row = session.get(VersionAnswerRow, document_id)
            if row is not None:
                session.delete(row)
                session.flush()
            if effective_from or version or areas:
                session.add(
                    VersionAnswerRow(
                        document_id=document_id,
                        project_id=project_id,
                        document_version=document.version,
                        effective_from=effective_from,
                        version=version,
                        regions=areas,
                        answered_by=_actor(),
                        answered_at=utc_now(),
                    )
                )
            _log(
                session,
                "curation.version_facts_changed",
                project_id,
                document_id,
                {
                    "effective_from": effective_from.isoformat() if effective_from else None,
                    "version_set": version is not None,
                    "area_count": len(areas or ()),
                },
            )

    def link(self, project_id: str, one_id: str, two_id: str) -> None:
        """These two are versions of one document, although their names do not say so."""
        if one_id == two_id:
            raise InvalidError(
                "This is the same document twice.",
                next_step="Choose two different documents.",
                code="curation.same_document",
            )
        documents = [_document(project_id, document_id) for document_id in (one_id, two_id)]
        with db.read_session() as session:
            known = _by_document(session, VersionFactsRow, [one_id, two_id])
        for document in documents:
            if document.id not in known:
                self._read(document)
        with db.session() as session:
            session.merge(
                VersionLinkRow(
                    one_id=min(one_id, two_id),
                    two_id=max(one_id, two_id),
                    project_id=project_id,
                    created_at=utc_now(),
                )
            )
            _log(session, "curation.versions_linked", project_id, one_id, {"other_id": two_id})

    # ---- Decisions -------------------------------------------------------------------------

    def retire(
        self,
        project_id: str,
        document_id: str,
        *,
        successor_id: str,
        retired_from: date,
        owner_name: str,
    ) -> None:
        """The owner confirms that another version takes its place from that day on.

        It works only for what the app would suggest now, from dates, areas and versions.
        """
        family, member = self._find(project_id, document_id)
        judgement = member.judgement
        if (
            member.state in OUT_OF_USE
            or judgement.successor_id != successor_id
            or judgement.replaced_from != retired_from
        ):
            raise VersionsShownAreOldError
        self._decide(VersionDecisionKind.RETIRED, family, member, owner_name, "", retired_from)

    def keep(
        self, project_id: str, document_ids: Sequence[str], *, owner_name: str, reason: str
    ) -> None:
        """These documents stay next to each other. The app does not ask again."""
        found = [self._find(project_id, key) for key in dict.fromkeys(document_ids)]
        if any(member.state in OUT_OF_USE for _, member in found):
            raise VersionsShownAreOldError
        for family, member in found:
            self._decide(VersionDecisionKind.KEPT, family, member, owner_name, reason)

    def bring_back(
        self, project_id: str, document_id: str, *, owner_name: str, reason: str
    ) -> None:
        """Use a retired document again, for example for old cases. It needs a reason."""
        if not reason.strip():
            raise InvalidError(
                "There is no reason yet.",
                next_step="Write why this old version is needed.",
                code="curation.reason_missing",
            )
        family, member = self._find(project_id, document_id)
        if member.state not in OUT_OF_USE:
            raise ConflictError(
                "This document is in use already.",
                next_step="Load the list again.",
                code="curation.document_not_retired",
            )
        self._decide(VersionDecisionKind.BROUGHT_BACK, family, member, owner_name, reason)

    def _decide(
        self,
        kind: VersionDecisionKind,
        family: Family,
        member: Member,
        owner_name: str,
        reason: str,
        retired_from: date | None = None,
    ) -> None:
        owner = " ".join(owner_name.split())
        if not owner:
            raise InvalidError(
                "The name of the owner is missing.",
                next_step="Enter who is responsible for this document and confirms this.",
                code="curation.owner_missing",
            )
        project_id = member.document.project_id
        successor_id = member.successor_id
        # It can be gone by now, and then the decision holds only its ID.
        successor = family.member(successor_id)
        with db.session() as session:
            row = VersionDecisionRow(
                id=new_id(),
                project_id=project_id,
                document_id=member.id,
                document_version=member.document.version,
                kind=kind,
                successor_id=successor_id,
                successor_version=successor.document.version if successor else None,
                retired_from=retired_from,
                evidence=_evidence(member, successor),
                reason=" ".join(reason.split()),
                owner_name=owner,
                entered_by=_actor(),
                decided_at=utc_now(),
            )
            session.add(row)
            _log(
                session,
                _ACTIONS[kind],
                project_id,
                member.id,
                {
                    "successor_id": successor_id,
                    "retired_from": retired_from.isoformat() if retired_from else None,
                },
            )

    def retired(self, project_id: str) -> set[str]:
        """The documents that no later step may use today."""
        with db.read_session() as session:
            return {
                row.document_id
                for row in _newest_decisions(session, project_id).values()
                if _is_out(row, self.today())
            }

    def history(self, document_ids: Iterable[str]) -> dict[str, list[VersionDecisionRow]]:
        """Every decision about these documents, the newest first."""
        row = VersionDecisionRow
        found: defaultdict[str, list[VersionDecisionRow]] = defaultdict(list)
        with db.read_session() as session:
            for some in batched(document_ids, 500):
                query = sa.select(row).where(row.document_id.in_(some)).order_by(row.id.desc())
                for decision in session.scalars(query):
                    found[decision.document_id].append(decision)
        return dict(found)


_ACTIONS = {
    VersionDecisionKind.RETIRED: "curation.document_retired",
    VersionDecisionKind.KEPT: "curation.versions_kept",
    VersionDecisionKind.BROUGHT_BACK: "curation.document_brought_back",
}


# ---- Which documents belong together ------------------------------------------------------


def _links(session: Session, project_id: str, near: float) -> list[tuple[str, str]]:
    """Documents with the same name, or with the same title and nearly the same text."""
    row = VersionFactsRow
    several = (
        sa.select(row.name_digest)
        .where(row.project_id == project_id, row.name_digest.is_not(None))
        .group_by(row.name_digest)
        .having(sa.func.count() > 1)
    )
    same_name: defaultdict[str | None, list[str]] = defaultdict(list)
    for digest, document_id in session.execute(
        sa.select(row.name_digest, row.document_id).where(
            row.project_id == project_id, row.name_digest.in_(several)
        )
    ):
        same_name[digest].append(document_id)
    links = [link for some in same_name.values() for link in pairwise(sorted(some))]
    pair, one, two = DuplicatePairRow, aliased(row), aliased(row)
    same_title = session.execute(
        sa.select(pair.one_id, pair.two_id)
        .join(one, one.document_id == pair.one_id)
        .join(two, two.document_id == pair.two_id)
        .where(
            pair.project_id == project_id,
            one.title_digest == two.title_digest,
            sa.or_(pair.same_text, pair.overlap >= near),
        )
    )
    links += [(one_id, two_id) for one_id, two_id in same_title]
    by_hand = sa.select(VersionLinkRow.one_id, VersionLinkRow.two_id)
    rows = session.execute(by_hand.where(VersionLinkRow.project_id == project_id))
    return links + [(one_id, two_id) for one_id, two_id in rows]


def _has_signal(
    documents: Sequence[Document],
    facts: Mapping[str, VersionFactsRow],
    answers: Mapping[str, VersionAnswerRow],
) -> bool:
    """Whether anything says that these are versions, and not only things with one name.

    Without it, the minutes of every meeting would be old versions of each other.
    """
    if any(
        document.id in answers
        or ((row := facts.get(document.id)) and (row.date_quotes or row.version))
        for document in documents
    ):
        return True
    years = {reading.year_of(document.name) for document in documents} - {None}
    return len(years) > 1


def _family(
    documents: Sequence[Document],
    facts: Mapping[str, VersionFactsRow],
    answers: Mapping[str, VersionAnswerRow],
    decisions: Mapping[str, VersionDecisionRow],
    today: date,
) -> Family:
    versions = {
        document.id: _version(document, facts.get(document.id), answers.get(document.id))
        for document in documents
    }
    judged = order.judge(list(versions.values()), today)
    members = [
        Member(
            document,
            facts=_same_version(facts.get(document.id), document),
            answer=_same_version(answers.get(document.id), document),
            version=versions[document.id],
            judgement=judged[document.id],
            decision=decisions.get(document.id),
            state=_state(judged[document.id], decisions.get(document.id), today),
        )
        for document in documents
    ]
    return Family(tuple(sorted(members, key=_place)))


def _place(member: Member) -> tuple[date, tuple[int, ...], str]:
    """Without a date at the end, because it needs a person."""
    version = member.version
    number = reading.order_of(version.version) if version.version else ()
    return version.effective_from or date.max, number, member.id


def _same_version[Row: (VersionFactsRow, VersionAnswerRow)](
    row: Row | None, document: Document
) -> Row | None:
    return row if row is not None and row.document_version == document.version else None


def _version(
    document: Document, read: VersionFactsRow | None, answer: VersionAnswerRow | None
) -> order.Version:
    """What a person said counts first, and only for the file that they saw."""
    facts, said = _same_version(read, document), _same_version(answer, document)
    day = said.effective_from if said else None
    problem = None
    if day is None and facts:
        day = facts.effective_from
        problem = DateProblem(facts.date_problem) if facts.date_problem else None
    areas = (said.regions if said else None) or (facts.regions if facts else ())
    return order.Version(
        document.id,
        effective_from=day,
        date_problem=problem,
        version=(said.version if said else None) or (facts.version if facts else None),
        regions=tuple(areas),
        text=facts.text_digest if facts else document.id,
        changed=facts is None,
    )


def _state(
    judgement: Judgement, decision: VersionDecisionRow | None, today: date
) -> DocumentVersionState:
    now = DocumentVersionState(judgement.standing)
    if decision is None:
        return now
    if decision.kind == VersionDecisionKind.RETIRED:
        out = _is_out(decision, today)
        return DocumentVersionState.RETIRED if out else DocumentVersionState.RETIRES_LATER
    if decision.kind == VersionDecisionKind.BROUGHT_BACK:
        return DocumentVersionState.KEPT
    # The owner kept it next to one version. Another one that would replace it is a new question.
    same = judgement.successor_id in (None, decision.successor_id)
    return (
        DocumentVersionState.KEPT
        if same and now in (*TO_CONFIRM, DocumentVersionState.ASK)
        else now
    )


def _is_out(decision: VersionDecisionRow, today: date) -> bool:
    return (
        decision.kind == VersionDecisionKind.RETIRED
        and decision.retired_from is not None
        and decision.retired_from <= today
    )


# ---- Evidence -----------------------------------------------------------------------------


def facts_of(member: Member) -> dict[str, Any]:
    """What is known about a document, and whether the document or a person said it."""
    facts, answer = member.facts, member.answer
    version = member.version

    def by(value: object) -> str | None:
        return "person" if value else None

    by_hand = answer is not None and answer.effective_from is not None
    return {
        "effective_from": version.effective_from.isoformat() if version.effective_from else None,
        "date_said_by": by(by_hand) or ("document" if version.effective_from else None),
        "date_quotes": list(facts.date_quotes) if facts else [],
        "version": version.version,
        "version_said_by": by(answer and answer.version)
        or ("document" if version.version else None),
        "version_quote": facts.version_quote if facts else None,
        "areas": regions.names(version.regions),
        "areas_said_by": by(answer and answer.regions) or ("document" if version.regions else None),
        "area_quotes": list(facts.region_quotes) if facts else [],
    }


def _evidence(member: Member, successor: Member | None) -> dict[str, Any]:
    """What the owner saw. It stays as it was, whatever happens to the documents later."""
    return {
        "document": facts_of(member),
        "successor": facts_of(successor) if successor else None,
        "successor_name": successor.document.name if successor else None,
        "questions": [str(question) for question in member.judgement.questions],
    }


# ---- Rows ---------------------------------------------------------------------------------


def _read_before(session: Session, project_id: str) -> dict[str, tuple[int, str, int]]:
    row = VersionFactsRow
    query = sa.select(row.document_id, row.document_version, row.redaction_version, row.reader)
    return {
        document_id: (version, redaction, reader)
        for document_id, version, redaction, reader in session.execute(
            query.where(row.project_id == project_id)
        )
    }


def _newest_decisions(session: Session, project_id: str) -> dict[str, VersionDecisionRow]:
    row = VersionDecisionRow
    newest = (
        sa.select(sa.func.max(row.id)).where(row.project_id == project_id).group_by(row.document_id)
    )
    return {
        found.document_id: found
        for found in session.scalars(sa.select(row).where(row.id.in_(newest)))
    }


def _by_document[Row: (VersionFactsRow, VersionAnswerRow)](
    session: Session, table: type[Row], document_ids: Iterable[str]
) -> dict[str, Row]:
    found: dict[str, Row] = {}
    for some in batched(document_ids, 500):
        rows = session.scalars(sa.select(table).where(table.document_id.in_(some)))
        found |= {row.document_id: row for row in rows}
    return found


def _document(project_id: str, document_id: str) -> Document:
    wanted = DocumentFilter(project_id=project_id, document_ids=(document_id,))
    document = next(iter(iter_documents(registry.get(Sources), wanted)), None)
    if document is None:
        document = originals.deleted(project_id, [document_id]).get(document_id)
    if document is None:
        raise NotFoundError(
            "This document is not in the project any more.",
            next_step="Load the list again.",
            code="curation.document_not_found",
        )
    return replace(document, project_id=project_id)


def _title(clean: CleanDocument) -> str:
    redacted = clean.redacted
    return reading.title_of(
        [
            clean.text[redacted.from_source(part.start) : redacted.from_source(part.end)]
            for part in clean.source.passages
            if part.kind in _HEADINGS
        ][:3]
    )


def _actor() -> str:
    return registry.get(Security).identity.current().name


def _log(
    session: Session,
    action: str,
    project_id: str,
    document_id: str,
    details: Mapping[str, DetailValue],
) -> None:
    registry.get(Security).audit.record(
        action, "document", document_id, details, project_id=project_id, session=session
    )


__all__ = [
    "OUT_OF_USE",
    "TO_CONFIRM",
    "DocumentVersionState",
    "Family",
    "FamilyFilter",
    "Member",
    "OldVersions",
    "Report",
    "Standing",
    "VersionDecisionKind",
    "VersionQuestionKind",
    "facts_of",
]
