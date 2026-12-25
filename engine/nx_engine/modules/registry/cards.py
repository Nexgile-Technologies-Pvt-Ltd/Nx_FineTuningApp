"""Model cards, dataset cards and the list of all models (REG-10).

Every number comes from the registry or from the frozen dataset. A person writes only four
texts: purpose, limits, owner and risk class. Each release keeps its own copy of the card.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, raiseload

from nx_engine import __version__
from nx_engine.contracts.datasets import (
    Audience,
    Datasets,
    DatasetsError,
    DatasetVersion,
)
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import (
    GateDecision,
    GateRequest,
    Method,
    RegistryError,
    Score,
    ScoreAgainst,
    Version,
    VersionStatus,
)
from nx_engine.contracts.security import Actor, Audit, AuditCategory
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.registry.gates import StoreRecord
from nx_engine.modules.registry.lineage import Lineage
from nx_engine.modules.registry.models import (
    CardCopyRow,
    CardTextRow,
    DatasetIndexRow,
    DatasetLinkRow,
    DatasetPartRow,
    DecisionRow,
    ScoreRow,
    StatusChangeRow,
    VersionRow,
)
from nx_engine.modules.registry.ports import Clock, OpenSession, line_names

_log = logging.getLogger(__name__)

ANSWERED_USERS = (VersionStatus.LIVE.value, VersionStatus.CANARY.value)
METHOD_WORDS: Mapping[Method, str] = {
    Method.SFT_LORA: "Fine-tuning with LoRA",
    Method.SFT_QLORA: "Fine-tuning with QLoRA",
    Method.SFT_DORA: "Fine-tuning with DoRA",
    Method.SFT_FULL: "Full fine-tuning",
    Method.DPO: "Preference tuning (DPO)",
    Method.KTO: "Preference tuning (KTO)",
    Method.ORPO: "Preference tuning (ORPO)",
    Method.GRPO: "Reinforcement tuning (GRPO)",
    Method.CONTINUED_PRETRAINING: "Continued pretraining",
    Method.DISTIL_WRITTEN: "Distillation from written answers",
    Method.DISTIL_ON_POLICY: "On-policy distillation",
    Method.OTHER: "Other",
}
STATUS_WORDS: Mapping[VersionStatus, str] = {
    VersionStatus.CANDIDATE: "Candidate",
    VersionStatus.SHADOW: "Shadow",
    VersionStatus.CANARY: "Canary",
    VersionStatus.LIVE: "Live",
    VersionStatus.ROLLBACK_TARGET: "Rollback target",
    VersionStatus.RETIRED: "Retired",
}
_AGAINST = tuple(ScoreAgainst)


class CardKind(StrEnum):
    MODEL = "model"
    DATASET = "dataset"
    INVENTORY = "inventory"


class CardNotFoundError(RegistryError):
    code = "registry.card_not_found"
    status = 404
    next_step = "Open a model version, and choose “Model card”."


# What a card holds


class CardTexts(ContractModel):
    """The only parts that a person writes. None is an empty field."""

    purpose: str | None = None
    limits: str | None = None
    owner: str | None = None
    risk_class: str | None = None
    """In the words of the customer. The app does not judge a risk itself."""

    def empty(self) -> tuple[str, ...]:
        return tuple(name for name, value in self.model_dump().items() if value is None)


class ScoreLine(ContractModel):
    name: str | None
    """None for the whole test set."""
    against: ScoreAgainst
    value: float
    low: float
    high: float
    cases: int
    measured_at: UtcDatetime
    test_set_version_id: str


class CardFile(ContractModel):
    name: str
    sha256: str
    size_bytes: int


class CardTeacher(ContractModel):
    name: str
    terms_version: str | None


class UsedDataset(ContractModel):
    version_id: str
    name: str | None
    """None when the dataset cannot be read any more."""
    role: str
    row_count: int | None
    digest: str


class Release(ContractModel):
    decided_at: UtcDatetime
    decided_by: str
    reason: str
    ended_at: UtcDatetime | None = None


class ModelCard(ContractModel):
    format: Literal["nx.model-card/v1"] = "nx.model-card/v1"
    made_at: UtcDatetime
    made_with: str
    sample_data: bool
    version_id: str
    version_name: str
    line_id: str
    line_name: str
    project_name: str | None
    business_unit: str | None
    task: str | None
    state: str
    release: Release | None
    """The newest approval when this card was made."""
    texts: CardTexts
    texts_from: str | None
    """The older version that the texts were taken over from. None when they were written
    for this version."""
    base_name: str
    base_revision: str
    base_licence: str
    base_digest: str
    method: str
    precision: str | None
    trained_at: UtcDatetime | None
    registered_at: UtcDatetime
    settings: dict[str, str | int | float | bool | None]
    scores: list[ScoreLine]
    """Of the newest test."""
    tested_at: UtcDatetime | None
    datasets: list[UsedDataset]
    teachers: list[CardTeacher]
    files: list[CardFile]


class DocumentClass(StrEnum):
    """Who may see all documents behind a dataset. The names of people, groups and documents
    never go into a card."""

    EVERYONE = "everyone"
    RESTRICTED = "restricted"
    NOT_KNOWN = "not_known"


class DatasetCard(ContractModel):
    format: Literal["nx.dataset-card/v1"] = "nx.dataset-card/v1"
    made_at: UtcDatetime
    made_with: str
    sample_data: bool
    version_id: str
    name: str
    number: int
    project_name: str | None
    is_frozen: bool
    frozen_at: UtcDatetime | None
    digest: str | None
    texts: CardTexts
    row_count: int
    kinds: list[str]
    rows_by_split: dict[str, int]
    rows_by_category: dict[str, int]
    rows_by_check: dict[str, int]
    synthetic_count: int | None
    accepted_overlaps: int | None
    folders: int
    documents: int
    passages: int
    rows_without_source: int
    documents_class: DocumentClass
    allowed_groups: int | None
    allowed_people: int | None
    teachers: list[CardTeacher]
    used_by: list[str]
    """Model versions, for example "Claims triage, v3"."""


class ReleasedCard(ContractModel):
    """The cards as they were at one release. They never change."""

    decision_id: str
    made_at: UtcDatetime
    model: ModelCard
    datasets: list[DatasetCard]


class InventoryRow(ContractModel):
    version_id: str
    line_id: str
    model: str
    version: str
    project: str | None
    business_unit: str | None
    status: str
    traffic_percent: int
    owner: str
    risk_class: str | None
    purpose: str | None
    base_model: str
    base_licence: str
    method: str
    first_live_at: UtcDatetime | None
    last_live_until: UtcDatetime | None
    """None while it answers real users, and when it never did."""
    tested_at: UtcDatetime | None
    test_share: float | None
    test_low: float | None
    test_high: float | None
    test_cases: int | None
    released_by: str | None


@dataclass(frozen=True, slots=True)
class _Place:
    """Where a model line belongs. Read once for a whole list."""

    line: str
    project: str | None = None
    unit: str | None = None
    task: str | None = None
    is_practice: bool = False


class Cards:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        load_version: Callable[[str], Version],
        lineage: Lineage,
        projects: Projects,
        datasets: Datasets,
        audit: Audit,
        who: Callable[[], Actor],
        clock: Clock,
    ) -> None:
        self._session = session
        self._read = read_session
        self._load_version = load_version
        self._lineage = lineage
        self._projects = projects
        self._datasets = datasets
        self._audit = audit
        self._who = who
        self._clock = clock

    # The texts

    def texts(self, version: Version) -> tuple[CardTexts, str | None]:
        """Those of this version, or of the newest older one of its line that has some."""
        with self._read() as session:
            found = session.execute(
                select(CardTextRow, VersionRow.number)
                .join(VersionRow, VersionRow.id == CardTextRow.subject_id)
                .where(
                    CardTextRow.kind == CardKind.MODEL.value,
                    VersionRow.line_id == version.line_id,
                    VersionRow.number <= version.number,
                )
                .order_by(VersionRow.number.desc())
                .limit(1)
            ).first()
            texts = CardTexts() if found is None else _texts(found[0])
        if texts.owner is None:
            texts = texts.model_copy(update={"owner": version.owner_name})
        is_older = found is not None and found[1] != version.number
        return texts, f"v{found[1]}" if found is not None and is_older else None

    def _dataset_texts(self, dataset_version_id: str) -> CardTexts:
        with self._read() as session:
            row = session.get(CardTextRow, (CardKind.DATASET.value, dataset_version_id))
            return CardTexts() if row is None else _texts(row)

    def change_texts(self, kind: CardKind, subject_id: str, texts: CardTexts) -> None:
        """Takes the place of all four texts. The copies of earlier releases stay."""
        actor = self._who()
        if kind is CardKind.MODEL:
            version = self._load_version(subject_id)
            project_id, label = version.project_id, version.name
        else:
            dataset = self._dataset(subject_id)
            if dataset is None:
                raise CardNotFoundError(f"There is no dataset version with the ID {subject_id}.")
            project_id, label = dataset.project_id, f"{dataset.dataset_name}, {dataset.number}"
        clean = CardTexts(**{k: _clean(v) for k, v in texts.model_dump().items()})
        with self._session() as session:
            row = session.get(CardTextRow, (kind.value, subject_id))
            before = CardTexts() if row is None else _texts(row)
            changed = [k for k, v in clean.model_dump().items() if v != getattr(before, k)]
            if not changed:
                return
            values = {
                **clean.model_dump(),
                "changed_by": actor.name,
                "changed_at": self._clock(),
            }
            if row is None:
                session.add(CardTextRow(kind=kind.value, subject_id=subject_id, **values))
            else:
                for key, value in values.items():
                    setattr(row, key, value)
            self._audit.record(
                "registry.card_changed",
                "registry.card",
                subject_id,
                {"card": kind.value, "label": label, "fields": ", ".join(changed)},
                category=AuditCategory.CHANGE,
                project_id=project_id,
                actor=actor,
                session=session,
            )

    # A model card

    def model_card(self, version_id: str, *, state: str | None = None) -> ModelCard:
        version = self._load_version(version_id)
        texts, texts_from = self.texts(version)
        place = self._place(version.line_id, version.project_id)
        gaps = self._lineage.ensure(it.dataset_version_id for it in version.datasets)
        if gaps:
            _log.info("The card of %s has %s datasets without details", version_id, len(gaps))
        with self._read() as session:
            index = {
                row.dataset_version_id: row
                for row in session.scalars(
                    select(DatasetIndexRow).where(
                        DatasetIndexRow.dataset_version_id.in_(
                            [it.dataset_version_id for it in version.datasets]
                        )
                    )
                )
            }
            release = _release(session, version_id)
            used = [
                UsedDataset(
                    version_id=it.dataset_version_id,
                    name=None if row is None else f"{row.name}, version {row.number}",
                    role=it.role.value,
                    row_count=None if row is None else row.row_count,
                    digest=it.digest,
                )
                for it in version.datasets
                for row in [index.get(it.dataset_version_id)]
            ]
        scores = newest_test(version.scores)
        return ModelCard(
            made_at=self._clock(),
            made_with=f"Nx FineTuningApp {__version__}",
            sample_data=bool(version.settings.get("sample")),
            version_id=version.id,
            version_name=version.name,
            line_id=version.line_id,
            line_name=place.line,
            project_name=place.project,
            business_unit=place.unit,
            task=place.task,
            state=state or STATUS_WORDS[version.status],
            release=release,
            texts=texts,
            texts_from=texts_from,
            base_name=version.base.name,
            base_revision=version.base.revision,
            base_licence=version.base.licence,
            base_digest=version.base.digest,
            method=METHOD_WORDS[version.method],
            precision=version.precision,
            trained_at=version.trained_at,
            registered_at=version.registered_at,
            settings=dict(version.settings),
            scores=[_score_line(it) for it in scores],
            tested_at=scores[0].measured_at if scores else None,
            datasets=used,
            teachers=[
                CardTeacher(name=it.name, terms_version=it.terms_version) for it in version.teachers
            ],
            files=[
                CardFile(name=it.name, sha256=it.digest, size_bytes=it.size_bytes)
                for it in version.files
            ],
        )

    def _place(self, line_id: str, project_id: str) -> _Place:
        try:
            line = self._projects.get_line(line_id)
            project = self._projects.get(project_id)
        except (ProjectsError, NotAvailableError):
            return self._last_place(line_id)
        return _Place(
            line=line.name,
            project=project.name,
            unit=project.business_unit,
            task=line.task_description or None,
            is_practice=project.is_sample,
        )

    def _last_place(self, line_id: str) -> _Place:
        """The line is gone. Its newest release still knows the names."""
        with self._read() as session:
            content = session.scalar(
                select(CardCopyRow.content)
                .join(VersionRow, VersionRow.id == CardCopyRow.version_id)
                .where(VersionRow.line_id == line_id)
                .order_by(CardCopyRow.made_at.desc())
                .limit(1)
            )
        if content is None:
            return _Place(line_id)
        card = ReleasedCard.model_validate(content).model
        return _Place(card.line_name, card.project_name, card.business_unit, card.task)

    # A dataset card

    def dataset_card(self, dataset_version_id: str) -> DatasetCard:
        """From the dataset itself, and from the links that the registry keeps. A dataset that
        was deleted still has the card of its links."""
        found = self._dataset(dataset_version_id)
        self._lineage.ensure([dataset_version_id])
        name_of = line_names(self._projects)
        with self._read() as session:
            row = session.get(DatasetIndexRow, dataset_version_id)
            parts = session.execute(
                select(DatasetPartRow.kind, func.count())
                .where(DatasetPartRow.dataset_version_id == dataset_version_id)
                .group_by(DatasetPartRow.kind)
            )
            counted: dict[str, int] = {kind: count for kind, count in parts}
            users = session.execute(
                select(VersionRow.line_id, VersionRow.number)
                .join(DatasetLinkRow, DatasetLinkRow.version_id == VersionRow.id)
                .where(DatasetLinkRow.dataset_version_id == dataset_version_id)
                .order_by(VersionRow.line_id, VersionRow.number)
            ).all()
            if found is None and row is None:
                raise CardNotFoundError(
                    f"There is no dataset version with the ID {dataset_version_id}."
                )
            teachers = (
                [] if row is None else [(it["name"], it["terms_version"]) for it in row.teachers]
            )
            facts: dict[str, Any] = {
                "name": row.name if row is not None else "",
                "number": row.number if row is not None else 0,
                "digest": row.digest if row is not None else None,
                "row_count": row.row_count if row is not None else 0,
                "rows_without_source": row.rows_without_source if row is not None else 0,
            }
        if found is not None:
            facts |= {
                "name": found.dataset_name,
                "number": found.number,
                "digest": found.digest,
                "row_count": found.row_count,
            }
        audience = None if found is None else self._audience(dataset_version_id)
        if found is not None:
            teachers = [
                (f"{it.model_id} ({it.provider})", it.terms_version) for it in found.teachers
            ]
        return DatasetCard(
            made_at=self._clock(),
            made_with=f"Nx FineTuningApp {__version__}",
            sample_data=found is not None and found.sample_data,
            version_id=dataset_version_id,
            project_name=None if found is None else self._project_name(found.project_id),
            is_frozen=found is None or found.frozen_at is not None,
            frozen_at=None if found is None else found.frozen_at,
            texts=self._dataset_texts(dataset_version_id),
            kinds=[] if found is None else [it.value for it in found.kinds],
            rows_by_split={} if found is None else _counts(found.rows_by_split),
            rows_by_category={} if found is None else _counts(found.rows_by_category),
            rows_by_check={} if found is None else _counts(found.rows_by_check),
            synthetic_count=None if found is None else found.synthetic_count,
            accepted_overlaps=None if found is None else len(found.accepted_overlaps),
            folders=counted.get("folder", 0),
            documents=counted.get("document", 0),
            passages=counted.get("chunk", 0),
            documents_class=_class(audience),
            allowed_groups=None if audience is None else len(audience.groups),
            allowed_people=None if audience is None else len(audience.people),
            teachers=[
                CardTeacher(name=name, terms_version=terms)
                for name, terms in dict.fromkeys(teachers)
            ],
            used_by=[f"{name_of(line_id)}, v{number}" for line_id, number in users],
            **facts,
        )

    def _dataset(self, dataset_version_id: str) -> DatasetVersion | None:
        try:
            return self._datasets.get_version(dataset_version_id)
        except (DatasetsError, NotAvailableError):
            return None

    def _audience(self, dataset_version_id: str) -> Audience | None:
        try:
            return self._datasets.audience(dataset_version_id)
        except (DatasetsError, NotAvailableError):
            return None

    def _project_name(self, project_id: str) -> str | None:
        try:
            return self._projects.get(project_id).name
        except (ProjectsError, NotAvailableError):
            return None

    # The copies of the releases

    def witness(self, request: GateRequest) -> tuple[StoreRecord, CardTexts]:
        """Collects the cards now, and stores them together with the decision. The texts also
        go into the signed evidence pack."""
        version_id = request.subjects[0].id
        version = self._load_version(version_id)
        model = self.model_card(version_id, state="Approved for release")
        datasets = [
            self.dataset_card(it)
            for it in dict.fromkeys(link.dataset_version_id for link in version.datasets)
            if self._has_card(it)
        ]

        def store(session: Session, decision: GateDecision) -> None:
            released = ReleasedCard(
                decision_id=decision.id,
                made_at=self._clock(),
                model=model.model_copy(update={"release": _released(decision)}),
                datasets=datasets,
            )
            session.add(
                CardCopyRow(
                    decision_id=decision.id,
                    version_id=version_id,
                    content=released.model_dump(mode="json"),
                    made_at=released.made_at,
                )
            )

        return store, model.texts

    def _has_card(self, dataset_version_id: str) -> bool:
        with self._read() as session:
            if session.get(DatasetIndexRow, dataset_version_id) is not None:
                return True
        return self._dataset(dataset_version_id) is not None

    def released(self, version_id: str) -> tuple[ReleasedCard, ...]:
        """The newest first."""
        with self._read() as session:
            found = session.scalars(
                select(CardCopyRow.content)
                .where(CardCopyRow.version_id == version_id)
                .order_by(CardCopyRow.made_at.desc(), CardCopyRow.decision_id.desc())
            ).all()
        return tuple(ReleasedCard.model_validate(it) for it in found)

    def released_with(self, version_id: str, decision_id: str) -> ReleasedCard:
        with self._read() as session:
            row = session.get(CardCopyRow, decision_id)
            if row is None or row.version_id != version_id:
                raise CardNotFoundError("This version has no card for that release.")
            return ReleasedCard.model_validate(row.content)

    # The list of all models

    def inventory(self, *, also_never_live: bool = False) -> list[InventoryRow]:
        """Every version that answers real users or ever did, by name and then the newest first.
        Nothing of the practice project is in it, because all of that is made up."""
        with self._read() as session:
            lives = _live_times(session)
            versions = [
                it
                for it in session.scalars(select(VersionRow).options(raiseload("*")))
                if also_never_live or it.id in lives or it.status in ANSWERED_USERS
            ]
            texts = _all_texts(session)
            tests = _last_tests(session)
            deciders = _deciders(session)
            rows = [
                (
                    InventoryRow(
                        version_id=it.id,
                        line_id=it.line_id,
                        model=it.line_id,
                        version=f"v{it.number}",
                        project=None,
                        business_unit=None,
                        status=STATUS_WORDS[VersionStatus(it.status)],
                        traffic_percent=it.traffic_percent,
                        owner=text.owner or it.owner_name,
                        risk_class=text.risk_class,
                        purpose=text.purpose,
                        base_model=it.base_name,
                        base_licence=it.base_licence,
                        method=METHOD_WORDS[Method(it.method)],
                        first_live_at=lives.get(it.id, (None, None))[0],
                        last_live_until=lives.get(it.id, (None, None))[1],
                        tested_at=None if test is None else test.measured_at,
                        test_share=None if test is None else test.value,
                        test_low=None if test is None else test.low,
                        test_high=None if test is None else test.high,
                        test_cases=None if test is None else test.cases,
                        released_by=deciders.get(it.id),
                    ),
                    it.project_id,
                    it.number,
                )
                for it in versions
                for text in [_text_for(texts.get(it.line_id, ()), it.number)]
                for test in [tests.get(it.id)]
            ]
        places = {
            line_id: self._place(line_id, project_id)
            for line_id, project_id in {(row.line_id, project) for row, project, _ in rows}
        }
        named = [
            (
                row.model_copy(
                    update={
                        "model": places[row.line_id].line,
                        "project": places[row.line_id].project,
                        "business_unit": places[row.line_id].unit,
                    }
                ),
                number,
            )
            for row, _, number in rows
            if not places[row.line_id].is_practice
        ]
        named.sort(key=lambda it: (it[0].model.casefold(), it[0].line_id, -it[1]))
        return [row for row, _ in named]


# Small helpers


def _clean(value: str | None) -> str | None:
    return (value or "").strip() or None


def _texts(row: CardTextRow) -> CardTexts:
    return CardTexts(
        purpose=row.purpose, limits=row.limits, owner=row.owner, risk_class=row.risk_class
    )


def _counts(found: Mapping[Any, int]) -> dict[str, int]:
    return {str(getattr(key, "value", key)): count for key, count in found.items()}


def _class(audience: Audience | None) -> DocumentClass:
    if audience is None or not audience.known:
        return DocumentClass.NOT_KNOWN
    return DocumentClass.EVERYONE if audience.everyone else DocumentClass.RESTRICTED


def newest_test(scores: Iterable[Score]) -> list[Score]:
    """The scores of the newest test run: the whole set first, then its parts by name."""
    found = list(scores)
    if not found:
        return []
    newest = max(found, key=lambda it: it.measured_at)
    mine = [it for it in found if it.evaluation_id == newest.evaluation_id]
    return sorted(
        mine, key=lambda it: (_AGAINST.index(it.against), it.slice_name is not None, it.slice_name)
    )


def _score_line(score: Score) -> ScoreLine:
    return ScoreLine(
        name=score.slice_name,
        against=score.against,
        value=score.value,
        low=score.low,
        high=score.high,
        cases=score.cases,
        measured_at=score.measured_at,
        test_set_version_id=score.test_set_version_id,
    )


def _released(decision: GateDecision) -> Release:
    return Release(
        decided_at=decision.decided_at, decided_by=decision.decided_by.name, reason=decision.reason
    )


def _release(session: Session, version_id: str) -> Release | None:
    """The newest approval of a version."""
    row = session.execute(
        select(DecisionRow)
        .join(CardCopyRow, CardCopyRow.decision_id == DecisionRow.id)
        .where(CardCopyRow.version_id == version_id)
        .order_by(DecisionRow.decided_at.desc())
        .limit(1)
    ).scalar()
    if row is None:
        return None
    return Release(
        decided_at=row.decided_at,
        decided_by=row.decided_by_name,
        reason=row.reason,
        ended_at=row.ended_at,
    )


def _live_times(session: Session) -> dict[str, tuple[datetime, datetime | None]]:
    """When each version first answered real users, and when it stopped. None means that it
    still does."""
    found: dict[str, tuple[datetime, datetime | None]] = {}
    for version_id, before, after, at in session.execute(
        select(
            StatusChangeRow.version_id,
            StatusChangeRow.before,
            StatusChangeRow.after,
            StatusChangeRow.at,
        ).order_by(StatusChangeRow.id)
    ):
        if after in ANSWERED_USERS:
            first = found[version_id][0] if version_id in found else at
            found[version_id] = (first, None)
        elif before in ANSWERED_USERS and version_id in found:
            found[version_id] = (found[version_id][0], at)
    return found


def _all_texts(session: Session) -> dict[str, list[tuple[int, CardTexts]]]:
    """By model line, the newest version first."""
    found: dict[str, list[tuple[int, CardTexts]]] = {}
    for line_id, number, row in session.execute(
        select(VersionRow.line_id, VersionRow.number, CardTextRow)
        .join(CardTextRow, CardTextRow.subject_id == VersionRow.id)
        .where(CardTextRow.kind == CardKind.MODEL.value)
        .order_by(VersionRow.number.desc())
    ):
        found.setdefault(line_id, []).append((number, _texts(row)))
    return found


def _text_for(known: Sequence[tuple[int, CardTexts]], number: int) -> CardTexts:
    return next((texts for older, texts in known if older <= number), CardTexts())


def _last_tests(session: Session) -> dict[str, ScoreRow]:
    """The whole-set result of the newest test of each version."""
    found: dict[str, ScoreRow] = {}
    rows = session.scalars(select(ScoreRow).where(ScoreRow.slice_name.is_(None)))

    def rank(row: ScoreRow) -> tuple[datetime, int]:
        return row.measured_at, -_AGAINST.index(ScoreAgainst(row.against))

    for row in rows:
        best = found.get(row.version_id)
        if best is None or rank(row) > rank(best):
            found[row.version_id] = row
    return found


def _deciders(session: Session) -> dict[str, str]:
    """Who approved the newest release of each version."""
    return {
        version_id: name
        for version_id, name in session.execute(
            select(CardCopyRow.version_id, DecisionRow.decided_by_name)
            .join(DecisionRow, DecisionRow.id == CardCopyRow.decision_id)
            .order_by(DecisionRow.decided_at)
        )
    }
