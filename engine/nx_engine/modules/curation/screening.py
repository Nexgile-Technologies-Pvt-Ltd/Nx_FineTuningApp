"""The only way to the text of a document.

Every step that sorts, compares or cuts text gets it from `Screening.clean`. That call
finds and redacts personal data first, and refuses a document that is on hold. So no
text can reach a chunk, a pair or a model before redaction (CUR-5).
"""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.curation import CleanTexts
from nx_engine.contracts.security import (
    SecretNeedsEntryError,
    SecretNotFoundError,
    Security,
)
from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    DocumentText,
    Sources,
    SourcesError,
    TextNotAvailableError,
    iter_documents,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError, RefusedError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from . import originals
from .models import PrivacyDecisionRow, PrivacyRulesRow, ScreeningRow
from .privacy.detect import Detector, join_overlaps
from .privacy.languages import languages_of, unsupported
from .privacy.redact import RedactedText, redact
from .privacy.rules import PrivacyAction, PrivacyRules, RuleError, UnsupportedLanguage
from .privacy.structure import hints_for
from .privacy.types import Finding
from .rows import insert, numbers_in, texts_in
from .runs import Progress

#: A reason to hold a document that is no type of personal data.
UNSUPPORTED_LANGUAGE = "unsupported_language"

RELEASE, HOLD = "release", "hold"

_DETECTORS_KEPT = 4


def stand_in_key_name(project_id: str) -> str:
    return f"curation/{project_id}/stand_in_key"


class PrivacyStatus(StrEnum):
    #: The rules found nothing. That does not prove that nothing is there.
    NOTHING_FOUND = "nothing_found"
    REDACTED = "redacted"
    HELD = "held"
    #: It was on hold, and a person released it. The values are still redacted.
    RELEASED = "released"


class DocumentHeldError(RefusedError):
    """The document waits for a person, so nobody gets its text."""

    code = "curation.document_held"

    def __init__(self, reasons: Sequence[str]) -> None:
        super().__init__(
            "This document is on hold because of personal data.",
            next_step="Open Curation, look at the document, and release it or keep it out.",
        )
        self.reasons = tuple(reasons)


class RuleNotValidError(InvalidError):
    code = "curation.rule_not_valid"


class RulesChangedError(ConflictError):
    code = "curation.rules_changed"

    def __init__(self) -> None:
        super().__init__(
            "Somebody else changed these rules in the meantime.",
            next_step="Load the rules again, and then repeat your change.",
        )


@dataclass(frozen=True, slots=True)
class ProjectRules:
    """The rules that hold for a project now."""

    rules: PrivacyRules
    #: 0 means that nobody changed the rules that come with the app.
    number: int


@dataclass(frozen=True, slots=True)
class CleanDocument:
    """A document as every later step may see it."""

    document_id: str
    project_id: str
    #: As `sources` names it.
    version: int
    #: The redacted file name.
    name: str
    redacted: RedactedText
    #: The original passages. Use only their kind and position, never their text.
    source: DocumentText
    languages: tuple[str, ...]
    unchecked_languages: tuple[str, ...]
    #: The rules and the stand-in key that gave this text.
    redaction_version: str

    @property
    def text(self) -> str:
        return self.redacted.text


class Screening:
    """Rules, results and decisions about personal data."""

    def __init__(self) -> None:
        self._detectors: OrderedDict[str, Detector] = OrderedDict()
        self._lock = threading.Lock()

    # ---- Rules -------------------------------------------------------------------------

    def rules(self, project_id: str) -> ProjectRules:
        with db.read_session() as session:
            row = session.scalar(
                sa.select(PrivacyRulesRow)
                .where(PrivacyRulesRow.project_id == project_id)
                .order_by(PrivacyRulesRow.number.desc())
                .limit(1)
            )
        if row is None:
            return ProjectRules(PrivacyRules(), 0)
        return ProjectRules(PrivacyRules.from_dict(row.rules), row.number)

    def save_rules(self, project_id: str, rules: PrivacyRules, based_on: int) -> ProjectRules:
        """Save a new version. `based_on` is the number of the version that was changed."""
        with db.session() as session:
            number = (
                session.scalar(
                    sa.select(sa.func.max(PrivacyRulesRow.number)).where(
                        PrivacyRulesRow.project_id == project_id
                    )
                )
                or 0
            )
            if number != based_on:
                raise RulesChangedError
            before = self.rules(project_id)
            if before.rules.version == rules.version:
                return before
            session.add(
                PrivacyRulesRow(
                    id=new_id(),
                    project_id=project_id,
                    number=number + 1,
                    version=rules.version,
                    rules=rules.as_dict(),
                    created_at=utc_now(),
                )
            )
            registry.get(Security).audit.record(
                "curation.privacy_rules_changed",
                "privacy_rules",
                project_id,
                {
                    "number": number + 1,
                    "rules_version": rules.version,
                    "pattern_count": len(rules.patterns),
                    "word_list_count": len(rules.word_lists),
                    "exception_count": len(rules.exceptions),
                },
                project_id=project_id,
                session=session,
            )
        return ProjectRules(rules, number + 1)

    def detector(self, rules: PrivacyRules) -> Detector:
        """Compiling long word lists takes time, so the last few detectors are kept."""
        with self._lock:
            found = self._detectors.get(rules.version)
            if found is None:
                found = self._detectors[rules.version] = Detector(rules)
                if len(self._detectors) > _DETECTORS_KEPT:
                    self._detectors.popitem(last=False)
            self._detectors.move_to_end(rules.version)
            return found

    # ---- Check documents ---------------------------------------------------------------

    def check_all(self, project_id: str, progress: Progress) -> None:
        """Check every document that has no result under the rules of today."""
        rules = self.rules(project_id).rules
        documents = list(
            iter_documents(registry.get(Sources), DocumentFilter(project_id=project_id))
        )
        progress.total = len(documents)
        self._drop_missing(project_id, [document.id for document in documents], rules.version)
        for document in documents:
            try:
                row = self.screen(replace(document, project_id=project_id), rules)
                progress.counts[row.status] += 1
            except SourcesError:
                # Withdrawn or changed a moment ago. The Sources screen says why.
                progress.counts["not_readable"] += 1
            progress.step()
        registry.get(Security).audit.record(
            "curation.documents_checked",
            "project",
            project_id,
            {
                "rules_version": rules.version,
                "document_count": len(documents),
                "held_count": progress.counts[PrivacyStatus.HELD],
            },
            project_id=project_id,
        )

    def screen(self, document: Document, rules: PrivacyRules | None = None) -> ScreeningRow:
        """Return the result for this version of the document, and make it when needed."""
        rules = rules or self.rules(document.project_id).rules
        row = self._result(document.id, document.version, rules.version)
        if row is None:
            text = registry.get(Sources).get_text(document.id, version=document.version)
            row = self._new_result(document, text, rules)
        return row

    def _new_result(
        self, document: Document, text: DocumentText, rules: PrivacyRules
    ) -> ScreeningRow:
        detector = self.detector(rules)
        found = detector.find(text.text, hints_for(text))
        in_name = _find_in_name(document.name, detector)
        counts = Counter(item.type for item in (*found, *in_name))
        languages = languages_of(text.text, text.languages)
        unchecked = unsupported(languages)
        reasons = [type for type in counts if rules.action(type) is PrivacyAction.HOLD]
        if unchecked and rules.unsupported_language is UnsupportedLanguage.HOLD:
            reasons.append(UNSUPPORTED_LANGUAGE)
        reasons.sort()
        row = ScreeningRow(
            id=new_id(),
            project_id=document.project_id,
            document_id=document.id,
            document_version=document.version,
            rules_version=rules.version,
            current=True,
            status=PrivacyStatus.NOTHING_FOUND,
            hold_reasons=reasons,
            findings=[[item.start, item.end, item.type, item.rule] for item in found],
            counts=dict(sorted(counts.items())),
            languages=list(languages),
            unchecked_languages=list(unchecked),
            created_at=utc_now(),
        )
        with db.session() as session:
            _apply(row, _latest_decision(session, document.id))
            values = {column.key: getattr(row, column.key) for column in ScreeningRow.__table__.c}
            # A run and a click may check the same document at the same time.
            session.execute(insert(session, ScreeningRow).values(values).on_conflict_do_nothing())
            stored = session.scalars(_same_result(document.id, document.version, rules.version))
            row = stored.one()
            _make_current(session, row)
        return row

    def _result(
        self, document_id: str, document_version: int, rules_version: str
    ) -> ScreeningRow | None:
        wanted = _same_result(document_id, document_version, rules_version)
        with db.read_session() as session:
            row = session.scalar(wanted)
            if row is None or row.current or _newer_exists(session, row):
                return row
        # The rules went back to an earlier version.
        with db.session() as session:
            row = session.scalars(wanted).one()
            _apply(row, _latest_decision(session, document_id))
            _make_current(session, row)
        return row

    def _drop_missing(self, project_id: str, present: Iterable[str], rules_version: str) -> None:
        """Documents that are gone at the source no longer appear in the lists.

        Neither does one without an original, once the rules have changed. Nobody can check
        it again.
        """
        there = set(present)
        without_text = originals.deleted(project_id)
        with db.session() as session:
            known = session.execute(
                sa.select(
                    ScreeningRow.id, ScreeningRow.document_id, ScreeningRow.rules_version
                ).where(ScreeningRow.project_id == project_id, ScreeningRow.current)
            )
            gone = [
                row_id
                for row_id, document_id, version in known
                if document_id not in there
                and not (document_id in without_text and version == rules_version)
            ]
            for first in range(0, len(gone), 500):
                session.execute(
                    sa.update(ScreeningRow)
                    .where(ScreeningRow.id.in_(gone[first : first + 500]))
                    .values(current=False)
                )

    # ---- The text for every later step -------------------------------------------------

    def clean(self, document_id: str, *, version: int | None = None) -> CleanDocument:
        """The redacted document. Raises `DocumentHeldError` when it is on hold."""
        document = registry.get(Sources).get_document(document_id, version=version)
        return self.clean_document(document)

    def clean_document(self, document: Document) -> CleanDocument:
        rules = self.rules(document.project_id).rules
        row = self.screen(document, rules)
        if row.status == PrivacyStatus.HELD:
            raise DocumentHeldError(row.hold_reasons)
        return self._clean(document, row, rules)

    def _clean(self, document: Document, row: ScreeningRow, rules: PrivacyRules) -> CleanDocument:
        source = registry.get(Sources).get_text(document.id, version=document.version)
        key = self._stand_in_key(document.project_id, rules)
        in_name = _find_in_name(document.name, self.detector(rules))
        return CleanDocument(
            document_id=document.id,
            project_id=document.project_id,
            version=document.version,
            name=redact(document.name, in_name, rules, key).text,
            redacted=redact(source.text, findings_of(row), rules, key),
            source=source,
            languages=tuple(row.languages),
            unchecked_languages=tuple(row.unchecked_languages),
            redaction_version=_redaction_version(rules, key),
        )

    def clean_texts(self, project_id: str, texts: Sequence[str]) -> CleanTexts:
        """The finds and rules of a document for texts that are none. Nothing is stored."""
        rules = self.rules(project_id).rules
        detector, key = self.detector(rules), self._stand_in_key(project_id, rules)
        cleaned = [redact(text, detector.find(text), rules, key) for text in texts]
        counts = Counter[str]()
        for text in cleaned:
            counts.update(text.counts)
        return CleanTexts(
            texts=tuple(text.text for text in cleaned),
            redactions=dict(sorted(counts.items())),
            hold_for=tuple(sorted({type for text in cleaned for type in text.hold_for})),
            unchecked_languages=unsupported(languages_of("\n".join(texts))),
            allows_unchecked_language=rules.unsupported_language is UnsupportedLanguage.ALLOW,
            redaction_version=_redaction_version(rules, key),
        )

    def for_typed_text(self, project_id: str) -> Callable[[str, str], RedactedText]:
        """Redacts what a person types into a text that was redacted before.

        The second text is the one of before. What stands there was decided with the document.
        """
        rules = self.rules(project_id).rules
        detector, key = self.detector(rules), self._stand_in_key(project_id, rules)

        def check(text: str, before: str) -> RedactedText:
            known = before.casefold()
            found = [
                item
                for item in detector.find(text)
                if text[item.start : item.end].casefold() not in known
            ]
            return redact(text, found, rules, key)

        return check

    def has_text(self, document: Document) -> bool:
        """Whether the app still has the text of a document that is not in use."""
        try:
            text = registry.get(Sources).get_text(
                document.id, version=document.version, allow_unchecked=True
            )
        except TextNotAvailableError:
            return False
        return bool(text.text)

    def redaction_version(self, project_id: str) -> str:
        """The version that a document cleaned now would get."""
        rules = self.rules(project_id).rules
        return _redaction_version(rules, self._stand_in_key(project_id, rules))

    @staticmethod
    def _stand_in_key(project_id: str, rules: PrivacyRules) -> bytes:
        """The key of the project. Only needed when the rules use stand-ins."""
        if PrivacyAction.STAND_IN not in {rules.action(type) for type in rules.types()}:
            return b""
        store = registry.get(Security).secrets
        name = stand_in_key_name(project_id)
        try:
            return store.get(name).reveal().encode()
        except (SecretNotFoundError, SecretNeedsEntryError):
            # Nobody can type this key in again. A new one gives new stand-ins, and the
            # redaction version changes with it, so older chunk sets count as out of date.
            key = secrets.token_hex(32)
            store.put(name, key, label="Key for the stand-ins of personal data")
            return key.encode()

    # ---- Decisions and lists -----------------------------------------------------------

    def current(self, document_id: str) -> ScreeningRow:
        """The newest result of a document."""
        with db.read_session() as session:
            row = session.scalar(
                sa.select(ScreeningRow)
                .where(ScreeningRow.document_id == document_id, ScreeningRow.current)
                .limit(1)
            )
        if row is None:
            raise NotFoundError(
                "This document was not checked for personal data yet.",
                next_step="Start the check of all documents first.",
                code="curation.document_not_checked",
            )
        return row

    def held(self, project_id: str, document_ids: Sequence[str] | None = None) -> set[str]:
        """Which of these documents are on hold, or of all documents."""
        query = sa.select(ScreeningRow.document_id).where(
            ScreeningRow.project_id == project_id,
            ScreeningRow.current,
            ScreeningRow.status == PrivacyStatus.HELD,
        )
        if document_ids is not None:
            query = query.where(ScreeningRow.document_id.in_(document_ids))
        with db.read_session() as session:
            return set(session.scalars(query))

    def decide(self, document_id: str, *, release: bool, seen: Sequence[str]) -> ScreeningRow:
        """Release a document, or keep it out. `seen` are the reasons on the screen."""
        shown = self.current(document_id)
        with db.session() as session:
            row = session.get_one(ScreeningRow, shown.id)
            if release and row.status != PrivacyStatus.HELD:
                raise ConflictError(
                    "This document is not on hold.",
                    next_step="Load the list again.",
                    code="curation.document_not_held",
                )
            if release and not set(row.hold_reasons) <= set(seen):
                raise ConflictError(
                    "The rules found something new in this document.",
                    next_step="Look at the document again before you release it.",
                    code="curation.hold_reasons_changed",
                )
            decision = PrivacyDecisionRow(
                id=new_id(),
                project_id=row.project_id,
                document_id=document_id,
                document_version=row.document_version,
                decision=RELEASE if release else HOLD,
                hold_reasons=row.hold_reasons,
                created_at=utc_now(),
            )
            session.add(decision)
            _apply(row, decision)
            registry.get(Security).audit.record(
                "curation.document_released" if release else "curation.document_held",
                "document",
                document_id,
                {
                    "document_version": row.document_version,
                    "rules_version": row.rules_version,
                    "reasons": ", ".join(row.hold_reasons)[:300],
                },
                project_id=row.project_id,
                session=session,
            )
        return row

    def list(
        self, project_id: str, page: PageRequest, *, status: PrivacyStatus | None, type: str | None
    ) -> Page[ScreeningRow]:
        query = sa.select(ScreeningRow).where(
            ScreeningRow.project_id == project_id, ScreeningRow.current
        )
        if status is not None:
            query = query.where(ScreeningRow.status == status)
        if type is not None:
            query = query.where(ScreeningRow.counts[type].as_integer() > 0)
        with db.read_session() as session:
            return db.paginate(session, query, page, key=ScreeningRow.id)

    def totals(self, project_id: str) -> Totals:
        """Numbers over all documents that were checked."""
        version = self.rules(project_id).rules.version
        here = (ScreeningRow.project_id == project_id) & ScreeningRow.current
        with db.read_session() as session:
            each = numbers_in(session, ScreeningRow.counts)
            status = session.execute(
                sa.select(ScreeningRow.status, sa.func.count())
                .where(here, ScreeningRow.rules_version == version)
                .group_by(ScreeningRow.status)
            )
            by_status = {name: count for name, count in status}
            old = session.scalar(
                sa.select(sa.func.count()).where(here, ScreeningRow.rules_version != version)
            )
            types = session.execute(
                sa.select(
                    each.c.key, sa.func.sum(sa.cast(each.c.value, sa.Integer)), sa.func.count()
                )
                .select_from(ScreeningRow)
                .join(each, sa.true())
                .where(here, ScreeningRow.rules_version == version)
                .group_by(each.c.key)
            )
            by_type = {name: (int(values), int(count)) for name, values, count in types}
            languages = texts_in(session, ScreeningRow.unchecked_languages)
            unchecked = session.execute(
                sa.select(languages.c.value, sa.func.count())
                .select_from(ScreeningRow)
                .join(languages, sa.true())
                .where(here, ScreeningRow.rules_version == version)
                .group_by(languages.c.value)
            )
            by_language = {name: int(count) for name, count in unchecked}
        return Totals(by_status, by_type, by_language, old or 0)


@dataclass(frozen=True, slots=True)
class Totals:
    by_status: Mapping[str, int]
    #: Type to the number of finds and the number of documents.
    by_type: Mapping[str, tuple[int, int]]
    #: Documents in languages without support.
    unchecked_languages: Mapping[str, int]
    #: Documents that were checked with older rules only.
    outdated: int


def findings_of(row: ScreeningRow) -> tuple[Finding, ...]:
    return tuple(Finding(start, end, type, rule) for start, end, type, rule in row.findings)


def _find_in_name(name: str, detector: Detector) -> tuple[Finding, ...]:
    """Finds in a file name, where `_` and `-` often stand for spaces."""
    spaced = re.sub(r"[_.+-]", " ", name)
    found = [*detector.find(name), *detector.find(spaced)]
    return tuple(join_overlaps(found))


def _redaction_version(rules: PrivacyRules, key: bytes) -> str:
    if not key:
        return rules.version
    return f"{rules.version}-{hashlib.sha256(b'stand-in key ' + key).hexdigest()[:8]}"


def _same_result(
    document_id: str, document_version: int, rules_version: str
) -> sa.Select[ScreeningRow]:
    return sa.select(ScreeningRow).where(
        ScreeningRow.document_id == document_id,
        ScreeningRow.document_version == document_version,
        ScreeningRow.rules_version == rules_version,
    )


def _newer_exists(session: Session, row: ScreeningRow) -> bool:
    """True when somebody reads an old version of a document that has a newer one."""
    newest = session.scalar(
        sa.select(sa.func.max(ScreeningRow.document_version)).where(
            ScreeningRow.document_id == row.document_id
        )
    )
    return newest is not None and newest > row.document_version


def _make_current(session: Session, row: ScreeningRow) -> None:
    if _newer_exists(session, row):
        row.current = False
        return
    session.execute(
        sa.update(ScreeningRow)
        .where(
            ScreeningRow.document_id == row.document_id,
            ScreeningRow.id != row.id,
            ScreeningRow.current,
        )
        .values(current=False)
    )
    row.current = True


def _latest_decision(session: Session, document_id: str) -> PrivacyDecisionRow | None:
    return session.scalar(
        sa.select(PrivacyDecisionRow)
        .where(PrivacyDecisionRow.document_id == document_id)
        .order_by(PrivacyDecisionRow.id.desc())
        .limit(1)
    )


def _apply(row: ScreeningRow, decision: PrivacyDecisionRow | None) -> None:
    """Set the status from the finds and the newest decision of a person.

    "Keep it out" holds for every later version. A release holds for the version that the
    person saw, and only as long as the rules find no new reason.
    """
    row.decision = None
    if decision is not None and decision.decision == HOLD:
        row.decision = HOLD
        row.status = PrivacyStatus.HELD
    elif row.hold_reasons:
        released = (
            decision is not None
            and decision.document_version == row.document_version
            and set(row.hold_reasons) <= set(decision.hold_reasons)
        )
        row.decision = RELEASE if released else None
        row.status = PrivacyStatus.RELEASED if released else PrivacyStatus.HELD
    else:
        row.status = PrivacyStatus.REDACTED if row.counts else PrivacyStatus.NOTHING_FOUND


def read_rules(rules: Mapping[str, object]) -> PrivacyRules:
    """Read rules from a form. A mistake in a rule becomes an error that the form can show."""
    try:
        return PrivacyRules.from_dict(rules)
    except RuleError as error:
        raise RuleNotValidError(error.detail, next_step=error.next_step) from error
