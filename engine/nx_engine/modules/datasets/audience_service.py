"""Keeps who can call the models of a line, compares it with who may see the documents, and records what a person allows
(DAT-12). `audience.py` has the calculation.

The app cannot see who uses an agent: a program of the company calls the gateway with one key for all its users. So a
person says it, once for each model line. Until then, only the people of the project count, and the screens say so.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import batched
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    Audience,
    AudienceCheck,
    AudienceGap,
    DatasetsError,
    Party,
    PartyKind,
    RowPurpose,
    VersionNotFoundError,
    VersionState,
)
from nx_engine.contracts.registry import TAKES_TRAFFIC, Registry, Version
from nx_engine.contracts.security import Identity, Right, RightRequiredError
from nx_engine.contracts.sources import (
    AccessState,
    ChangeKind,
    DocumentAccess,
    DocumentNotFoundError,
)
from nx_engine.core import registry
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.events import Event
from nx_engine.core.ids import new_id
from nx_engine.modules.datasets.audience import PROJECT, Gap, Gate, Rules, key_of, narrow_first
from nx_engine.modules.datasets.models import (
    CallersRecord,
    DatasetRecord,
    MemberRecord,
    OverrideRecord,
    PassageRow,
    RowPassage,
    RowRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.sources_of import documents_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

NAMES = 20
"""So many documents are named (proposed). The count says how many there are."""
IN_A_SENTENCE = 3
MOST_CALLERS = 200
LOOK_AGAIN = 300.0
"""Seconds. The home screen asks for each line again and again. A change that `sources` tells ends this at once."""
NO_DOCUMENT = "Rows that name no document"


class AudienceTooWideError(DatasetsError):
    """People could reach a model that knows more than they may see."""

    code = "datasets.audience_too_wide"
    status = 409


class CallersNotValidError(DatasetsError):
    code = "datasets.callers_not_valid"
    status = 422


class OverrideNotFoundError(DatasetsError):
    code = "datasets.override_not_found"
    status = 404


@dataclass(frozen=True, slots=True, kw_only=True)
class Callers:
    """Who can call the models of a line, as a person said it."""

    line_id: str
    parties: tuple[Party, ...]
    said_by: str | None = None
    said_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Override:
    """A person allowed that people can call a model although they may not see all of its documents."""

    id: str
    line_id: str
    version_id: str
    reason: str
    allowed: tuple[AudienceGap, ...]
    made_by: str
    made_at: datetime
    ended_by: str | None = None
    ended_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Limit:
    """One list of people and groups that narrows the audience, with the documents that have it."""

    parties: tuple[Party, ...]
    is_unknown: bool
    without_login: tuple[str, ...]
    documents: tuple[str, ...]
    document_count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class AudienceReport:
    """For the screen: the audience with what causes it."""

    audience: Audience
    limits: tuple[Limit, ...]
    limit_count: int
    people_count: int | None
    """None when a source does not name the members of a group."""
    document_count: int
    unknown_count: int
    rows_without_document: int


@dataclass(frozen=True, slots=True)
class _Compared:
    check: AudienceCheck
    # What nobody allowed: the kind and the login of a caller, and the digest of a list.
    open: frozenset[tuple[str, str, str]]


@dataclass(frozen=True, slots=True)
class _Found:
    rules: Rules
    names: Mapping[str, str]
    access: Mapping[str, DocumentAccess]
    rows_without_document: int


class Audiences:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets
        self._narrowed: dict[str, tuple[float, tuple[str, ...]]] = {}

    # Who may see the documents

    def report(self, version_id: str) -> AudienceReport:
        found = self._look(version_id)
        rules, limits = found.rules, found.rules.limits()
        people = rules.people()
        return AudienceReport(
            audience=self._audience(version_id, found),
            limits=tuple(
                Limit(
                    parties=_sorted(gate.parties.values()),
                    is_unknown=gate.is_unknown,
                    without_login=tuple(sorted(gate.without_login, key=str.casefold)),
                    documents=self._documents([gate], found),
                    document_count=len(gate.documents),
                )
                for gate in limits[:NAMES]
            ),
            limit_count=len(limits),
            people_count=None if people is None else len(people),
            document_count=len(found.access),
            unknown_count=sum(a.state is AccessState.UNKNOWN for a in found.access.values()),
            rows_without_document=found.rows_without_document,
        )

    def of(self, version_id: str) -> Audience:
        return self._audience(version_id, self._look(version_id))

    def _audience(self, version_id: str, found: _Found) -> Audience:
        rules = found.rules
        limits, cause, allowed = rules.limits(), rules.nobody_because(), rules.allowed()
        return Audience(
            version_id=version_id,
            known=rules.is_known,
            everyone=rules.for_everybody,
            outside_too=rules.outside_too,
            groups=tuple(p.name for p in allowed if p.kind is PartyKind.GROUP),
            people=tuple(p.name for p in allowed if p.kind is PartyKind.PERSON),
            rules=tuple(_sorted(gate.parties.values()) for gate in limits),
            is_empty=bool(cause),
            limited_by=self._documents(cause or limits, found),
            computed_at=self._datasets.now(),
        )

    @staticmethod
    def _documents(gates: Sequence[Gate], found: _Found) -> tuple[str, ...]:
        names = narrow_first(gates, found.names, NAMES)
        if len(names) < NAMES and found.rules.rows_without_document:
            names += [NO_DOCUMENT] if any(gate.is_unknown for gate in gates) else []
        return tuple(names)

    def _look_or_unknown(self, version_id: str) -> _Found:
        """A model can be older than the dataset that it learned from. Then nobody can look at the documents."""
        try:
            return self._look(version_id)
        except VersionNotFoundError:
            return _Found(Rules((), rows_without_document=True), {}, {}, 0)

    def _look(self, version_id: str) -> _Found:
        m = MemberRecord
        with self._datasets.reading() as session:
            key = self._datasets.find(session, version_id)[0].key
            names = self._names(session, key)
            # What a person wrote or a file brought can come from anywhere. An answer that says "I do not know"
            # holds nothing of a document.
            without = (
                select(RowRecord.rev)
                .join(m, m.rev == RowRecord.rev)
                .where(
                    m.version_key == key,
                    m.left_out.is_(None),
                    RowRecord.purpose == RowPurpose.ANSWER.value,
                    ~exists().where(RowPassage.rev == RowRecord.rev),
                )
            )
            rows = len(session.scalars(without).all())
        access = self._access(names)
        return _Found(Rules(access.values(), rows_without_document=rows > 0), names, access, rows)

    @staticmethod
    def _names(session: Session, version_key: int) -> dict[str, str]:
        """The documents of a version by ID, without the rows that are left out."""
        m = MemberRecord
        found = session.execute(
            select(PassageRow.document_id, PassageRow.document_name)
            .distinct()
            .join(RowPassage, RowPassage.passage_key == PassageRow.key)
            .join(m, m.rev == RowPassage.rev)
            .where(m.version_key == version_key, m.left_out.is_(None))
            .order_by(PassageRow.document_id, PassageRow.document_name)
        )
        return {document_id: name for document_id, name in found}

    def _access(self, document_ids: Iterable[str]) -> dict[str, DocumentAccess]:
        ids = list(document_ids)
        if not ids:
            return {}
        try:
            known = self._datasets.sources.get_access(ids)
        except DocumentNotFoundError:
            # A file from another workspace names documents that this one never had.
            here = documents_of(self._datasets.sources, ids)
            known = self._datasets.sources.get_access(list(here)) if here else {}
        except NotAvailableError:
            known = {}
        return {it: known.get(it) or DocumentAccess(it, AccessState.UNKNOWN) for it in ids}

    # Who can call the models

    def callers(self, line_id: str) -> Callers:
        with self._datasets.reading() as session:
            return self._callers(session, line_id)

    @staticmethod
    def _callers(session: Session, line_id: str) -> Callers:
        record = session.get(CallersRecord, line_id)
        if record is None:
            return Callers(line_id=line_id, parties=(PROJECT,))
        return Callers(
            line_id=line_id,
            parties=tuple(_party(values) for values in json.loads(record.parties)),
            said_by=record.said_by,
            said_at=record.said_at,
        )

    def choices(self, version_id: str) -> tuple[Party, ...]:
        """The groups and people that a person can choose from: those behind the documents, and every group that the
        login service knows."""
        gates = self._look(version_id).rules.gates
        found = {key_of(p): p for gate in gates for p in gate.parties.values() if p.login}
        directory = registry.get(Identity).login_directory()
        for group in () if directory is None else directory.groups():
            party = Party(kind=PartyKind.GROUP, name=group.name, login=group.login)
            found.setdefault(key_of(party), party)
        return _sorted(found.values())

    def say_who_calls(
        self, line_id: str, parties: Sequence[Party], *, reason: str | None = None
    ) -> Callers:
        """Keep who can call the models of a line. While one of them answers real users, a wider circle needs a reason."""
        wanted = _checked(parties)
        line = self._datasets.projects.get_line(line_id)
        self._datasets.require_writable(line_id)
        live = self._live(line_id)
        trained_on = dict.fromkeys(ref.dataset_version_id for v in live for ref in v.datasets)
        too_wide = [
            compared
            for dataset_id in trained_on
            if (compared := self._compare(dataset_id, line_id, wanted)).open
        ]
        if too_wide and not (reason or "").strip():
            raise AudienceTooWideError(
                f"A model of this line answers real users now. {' '.join(too_wide[0].check.reasons)}",
                next_step="Choose fewer people, or say why they may use it all the same.",
            )
        if too_wide and not registry.get(Identity).can(Right.APPROVE, line.project_id):
            raise RightRequiredError(
                "A model of this line answers real users now, so this needs somebody who may approve models."
            )
        now = self._datasets.now()
        with self._datasets.session() as session:
            record = session.get(CallersRecord, line_id)
            values = json.dumps([_as_dict(party) for party in wanted], ensure_ascii=False)
            if record is None:
                session.add(
                    CallersRecord(
                        line_id=line_id,
                        parties=values,
                        said_by=self._datasets.user(),
                        said_at=now,
                    )
                )
            else:
                record.parties = values
                record.said_by, record.said_at = self._datasets.user(), now
            self._datasets.audit.record(
                "datasets.callers_said",
                "line",
                line_id,
                {"kinds": _kinds(wanted), "count": len(wanted)},
                project_id=line.project_id,
                session=session,
            )
            for compared in too_wide:
                self._keep(session, compared, str(reason), line.project_id)
        return self.callers(line_id)

    def _live(self, line_id: str) -> list[Version]:
        """The versions that answer real users now."""
        try:
            found = registry.get(Registry).list_versions(line_id, statuses=tuple(TAKES_TRAFFIC))
        except NotAvailableError:
            return []
        return list(found.items)

    # The comparison

    def check(self, version_id: str, line_id: str) -> AudienceCheck:
        with self._datasets.reading() as session:
            self._datasets.find(session, version_id)
        return self._compare(version_id, line_id).check

    def _compare(
        self, version_id: str, line_id: str, parties: Sequence[Party] | None = None
    ) -> _Compared:
        found = self._look_or_unknown(version_id)
        with self._datasets.reading() as session:
            frozen_at = session.scalar(
                select(VersionRecord.frozen_at).where(VersionRecord.id == version_id)
            )
            said = self._callers(session, line_id)
            allowed = self._allowed(session, line_id)
        callers = said.parties if parties is None else tuple(parties)
        by_party: dict[tuple[PartyKind, str, str | None], list[Gap]] = {}
        not_allowed = set()
        for gap in found.rules.gaps(callers):
            kind, login = key_of(gap.party)
            pair = (kind.value, login, gap.gate.digest)
            by_party.setdefault((kind, login, allowed.get(pair)), []).append(gap)
            if pair not in allowed:
                not_allowed.add(pair)
        gaps = tuple(
            AudienceGap(
                party=some[0].party,
                documents=self._documents([gap.gate for gap in some], found),
                document_count=len(set().union(*(gap.gate.documents for gap in some))),
                override_id=override,
            )
            for (_, _, override), some in by_party.items()
        )
        reasons = tuple(_reason(gap) for gap in gaps if gap.override_id is None)
        check = AudienceCheck(
            version_id=version_id,
            line_id=line_id,
            allowed=not reasons,
            reasons=reasons,
            next_step=None
            if not reasons
            else "Open the audience of the dataset. Choose who can call the model, take the documents out, or "
            "allow it with a reason.",
            callers=callers,
            is_stated=said.said_at is not None,
            gaps=gaps,
            narrowed=_narrowed(frozen_at, found.access, found.names),
        )
        return _Compared(check, frozenset(not_allowed))

    # What a person allows

    @staticmethod
    def _allowed(session: Session, line_id: str) -> dict[tuple[str, str, str], str]:
        """What people allowed for this line, with the ID of the newest decision.

        It holds for these people and this list of who may see a document. When that list changes, or somebody else
        can call the model, a person has to look again.
        """
        records = session.scalars(
            select(OverrideRecord)
            .where(OverrideRecord.line_id == line_id, OverrideRecord.ended_at.is_(None))
            .order_by(OverrideRecord.made_at)
        )
        return {
            (kind, login, digest): record.id
            for record in records
            for kind, login, digest in json.loads(record.allowed)
        }

    def override(self, version_id: str, line_id: str, reason: str) -> AudienceCheck:
        """Record that a person allows what stands against opening a model of this line."""
        if not reason.strip():
            raise CallersNotValidError(
                "The reason is empty.", next_step="Say why these people may use the model."
            )
        project_id = self._datasets.projects.get_line(line_id).project_id
        self._datasets.require_writable(line_id)
        compared = self._compare(version_id, line_id)
        if compared.open:
            with self._datasets.session() as session:
                self._keep(session, compared, reason, project_id)
        return self.check(version_id, line_id)

    def _keep(self, session: Session, compared: _Compared, reason: str, project_id: str) -> None:
        check = compared.check
        open_gaps = [gap for gap in check.gaps if gap.override_id is None]
        record = OverrideRecord(
            id=new_id(),
            line_id=check.line_id,
            version_id=check.version_id,
            reason=reason.strip(),
            allowed=json.dumps(sorted(compared.open)),
            shown=json.dumps(
                [
                    {
                        "party": _as_dict(gap.party),
                        "documents": gap.documents,
                        "document_count": gap.document_count,
                    }
                    for gap in open_gaps
                ],
                ensure_ascii=False,
            ),
            made_by=self._datasets.user(),
            made_at=self._datasets.now(),
        )
        session.add(record)
        self._datasets.audit.record(
            "datasets.audience_overridden",
            "dataset_version",
            check.version_id,
            {
                "line_id": check.line_id,
                "override_id": record.id,
                "kinds": _kinds(gap.party for gap in open_gaps),
                "count": len(open_gaps),
                "document_count": max(gap.document_count for gap in open_gaps),
            },
            project_id=project_id,
            session=session,
        )

    def overrides(self, line_id: str) -> tuple[Override, ...]:
        """Every decision about this line, newest first, also those that ended."""
        with self._datasets.reading() as session:
            return tuple(
                _to_override(record)
                for record in session.scalars(
                    select(OverrideRecord)
                    .where(OverrideRecord.line_id == line_id)
                    .order_by(OverrideRecord.made_at.desc(), OverrideRecord.id.desc())
                )
            )

    def end_override(self, override_id: str) -> Override:
        """Take a decision back. A live model stays on, and its line shows the problem."""
        with self._datasets.session() as session:
            record = session.get(OverrideRecord, override_id)
            if record is None:
                raise OverrideNotFoundError(
                    "There is no such decision.", next_step="Load the page again."
                )
            if record.ended_at is None:
                record.ended_at = self._datasets.now()
                record.ended_by = self._datasets.user()
                self._datasets.audit.record(
                    "datasets.audience_override_ended",
                    "dataset_version",
                    record.version_id,
                    {"line_id": record.line_id, "override_id": record.id},
                    project_id=self._datasets.projects.get_line(record.line_id).project_id,
                    session=session,
                )
            session.flush()
            return _to_override(record)

    # When somebody loses their access

    def narrowed(self, session: Session, version: VersionRecord) -> tuple[str, ...]:
        """The documents that somebody may not see any more since the freeze. It is quick, for lists."""
        kept = self._narrowed.get(version.id)
        if kept is not None and time.monotonic() - kept[0] < LOOK_AGAIN:
            return kept[1]
        names = self._names(session, version.key)
        found = _narrowed(version.frozen_at, self._access(names), names)
        self._narrowed[version.id] = time.monotonic(), found
        return found

    def on_documents(self, events: Sequence[Event]) -> None:
        """For `TOPIC_DOCUMENT_CHANGED`. The screens and the watch over live models then look again."""
        changed = [e.data for e in events if e.data.get("kind") == ChangeKind.AUDIENCE_CHANGED]
        if not changed:
            return
        self._narrowed.clear()
        ids = {str(data["document_id"]) for data in changed if data.get("narrowed")}
        m = MemberRecord
        with self._datasets.reading() as session:
            pairs: dict[str, tuple[VersionRecord, DatasetRecord]] = {}
            for some in batched(sorted(ids), 500):
                rows = session.execute(
                    select(VersionRecord, DatasetRecord)
                    .distinct()
                    .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
                    .join(m, m.version_key == VersionRecord.key)
                    .join(RowPassage, RowPassage.rev == m.rev)
                    .join(PassageRow, PassageRow.key == RowPassage.passage_key)
                    .where(
                        PassageRow.document_id.in_(some),
                        m.left_out.is_(None),
                        VersionRecord.state == VersionState.FROZEN,
                    )
                )
                pairs |= {version.id: (version, dataset) for version, dataset in rows}
            for version, dataset in pairs.values():
                self._datasets.tell(version, dataset, "audience_narrowed")


def _checked(parties: Sequence[Party]) -> tuple[Party, ...]:
    if not parties:
        raise CallersNotValidError(
            "Nobody was chosen.", next_step="Choose at least “The people of this project”."
        )
    if len(parties) > MOST_CALLERS:
        raise CallersNotValidError(
            f"These are more than {MOST_CALLERS} people and groups.",
            next_step="Choose a group that they are all in.",
        )
    for party in parties:
        named = party.kind in (PartyKind.PERSON, PartyKind.GROUP)
        if named and not (party.login or "").strip():
            raise CallersNotValidError(
                f"“{party.name}” has no login.",
                next_step="Enter the email address of a person, or the ID of a group at the login service.",
            )
        if not named and party.login:
            raise CallersNotValidError(
                f"“{party.name}” stands for more than one person, so it has no login.",
                next_step="Choose a group or a person when you mean only some people.",
            )
    once = {key_of(p): replace(p, login=(p.login or "").strip() or None) for p in parties}
    return _sorted(once.values())


def _sorted(parties: Iterable[Party]) -> tuple[Party, ...]:
    order = list(PartyKind)
    return tuple(
        sorted(parties, key=lambda p: (order.index(p.kind), p.name.casefold(), p.login or ""))
    )


def _as_dict(party: Party) -> dict[str, Any]:
    return {"kind": party.kind.value, "name": party.name, "login": party.login}


def _kinds(parties: Iterable[Party]) -> str:
    """For the activity log, which holds no names of people and groups."""
    return ", ".join(sorted({party.kind.value for party in parties}))


def _party(values: Mapping[str, Any]) -> Party:
    return Party(kind=PartyKind(values["kind"]), name=values["name"], login=values["login"])


def _reason(gap: AudienceGap) -> str:
    names = [name for name in gap.documents if name != NO_DOCUMENT]
    shown = [f"“{name}”" for name in names[:IN_A_SENTENCE]]
    if more := gap.document_count - len(shown):
        shown.append(f"{more:,} more {'document' if more == 1 else 'documents'}")
    if NO_DOCUMENT in gap.documents:
        shown.append("rows that name no document")
    what = shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} and {shown[-1]}"
    if gap.party.kind is PartyKind.GROUP:
        who = f"The app does not see that all people in “{gap.party.name}” may see"
    elif gap.party.kind is PartyKind.PERSON:
        who = f"{gap.party.name} can call the model, and is not on the list of who may see"
    elif gap.party.kind is PartyKind.COMPANY:
        who = "Everybody at the company can call the model, and not all of them may see"
    else:
        who = "Everybody can call the model, also outside the company, and not all of them may see"
    return f"{who} {what}. The model learned from it."


def _narrowed(
    since: datetime | None, access: Mapping[str, DocumentAccess], names: Mapping[str, str]
) -> tuple[str, ...]:
    if since is None:
        return ()
    late = {names[it] for it, one in access.items() if one.narrowed_at and one.narrowed_at > since}
    return tuple(sorted(late, key=str.casefold))


def _to_override(record: OverrideRecord) -> Override:
    return Override(
        id=record.id,
        line_id=record.line_id,
        version_id=record.version_id,
        reason=record.reason,
        allowed=tuple(
            AudienceGap(
                party=_party(one["party"]),
                documents=tuple(one["documents"]),
                document_count=one["document_count"],
                override_id=record.id,
            )
            for one in json.loads(record.shown)
        ),
        made_by=record.made_by,
        made_at=record.made_at,
        ended_by=record.ended_by,
        ended_at=record.ended_at,
    )
