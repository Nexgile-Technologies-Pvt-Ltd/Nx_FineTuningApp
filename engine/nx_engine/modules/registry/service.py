"""The registry: which versions exist, what they are made of, and their state."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import asdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.distill import Distill
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.registry import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    TAKES_TRAFFIC,
    TOPIC_FILES_DELETED,
    TOPIC_HOLD_CHANGED,
    TOPIC_STATUS_CHANGED,
    TOPIC_VERSION_DAMAGED,
    TOPIC_VERSION_REGISTERED,
    BaseModel,
    BaseModelMismatchError,
    DatasetRef,
    DatasetRole,
    Direction,
    Exports,
    FileChangedError,
    FileRole,
    Gate,
    GateDecision,
    GateKind,
    GateProblem,
    GateRequest,
    Gates,
    Health,
    Hold,
    InvalidCursorError,
    InvalidVersionError,
    LinkReport,
    LoadPermit,
    LoadPurpose,
    LoadRefusedError,
    Method,
    NewVersion,
    NodeKind,
    NotReleasedError,
    Registry,
    RegistryError,
    RunAlreadyRegisteredError,
    Score,
    ScoreAgainst,
    ServeCheck,
    SignatureMissingError,
    StatusChange,
    StatusChangeRefusedError,
    StatusConflictError,
    TeacherRef,
    Trace,
    Version,
    VersionDamagedError,
    VersionFile,
    VersionHeldError,
    VersionInUseError,
    VersionNotFoundError,
    VersionOrigin,
    VersionPage,
    VersionStatus,
    check_build,
    explain_hold,
    explain_refusal,
    why_unusable,
)
from nx_engine.contracts.security import (
    THE_APP,
    Actor,
    ActorKind,
    Audit,
    AuditCategory,
    AuditResult,
    Details,
    Egress,
    Identity,
    Retention,
    Secrets,
    Security,
    SecurityError,
)
from nx_engine.contracts.sources import Sources
from nx_engine.contracts.training import RUN_FINISHED, Training
from nx_engine.core import artifacts, db, events, host, jobs
from nx_engine.core import registry as modules
from nx_engine.core.artifacts import FileMissingError, FileState
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now
from nx_engine.modules.registry.approvers import Approvers
from nx_engine.modules.registry.audience import Audience
from nx_engine.modules.registry.card_templates import Templates
from nx_engine.modules.registry.cards import Cards
from nx_engine.modules.registry.evidence import Collector
from nx_engine.modules.registry.gates import GateService, StoreRecord
from nx_engine.modules.registry.keeper import WeightsKeeper
from nx_engine.modules.registry.lineage import Lineage
from nx_engine.modules.registry.makers import Makers
from nx_engine.modules.registry.models import (
    DatasetLinkRow,
    FileRow,
    LineRow,
    ScoreRow,
    StatusChangeRow,
    VersionRow,
)
from nx_engine.modules.registry.packs import Packs
from nx_engine.modules.registry.participant import IN_SERVICE, ApproveStage
from nx_engine.modules.registry.ports import (
    Clock,
    FileStore,
    OpenSession,
    People,
    Publish,
    is_plain_path,
    later,
    line_names,
    one_line,
    practice_projects,
)
from nx_engine.modules.registry.releases import Releases
from nx_engine.modules.registry.runs import RunRegistrar
from nx_engine.modules.registry.signing import Signer
from nx_engine.modules.registry.stand_ins import StandIns
from nx_engine.modules.registry.ticker import Ticker
from nx_engine.modules.registry.tickets.service import Tickets

_log = logging.getLogger(__name__)

_DIGEST = re.compile(r"[0-9a-f]{64}")
_MOVING_REVISIONS = frozenset({"", "main", "master", "head", "latest"})
_UNSAFE_FILE_TYPES = (".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle", ".joblib")
_ATTEMPTS = 5
_IN_USE = {
    **IN_SERVICE,
    VersionStatus.ROLLBACK_TARGET: "is the one to go back to when the live version fails",
}
TICKET_SECONDS = 30.0
"""How often the app looks at the tickets of the projects that have a ticket tool."""

_PRACTICE_NEXT_STEP = "Talk to it in the test chat, or train a model on your own documents."

_lock = threading.Lock()
_open: tuple[object, RegistryService] | None = None
_stop_listening: Callable[[], None] | None = None
_ticker: Ticker | None = None


def create(contract: type[Any] = Registry) -> Any:
    """Return ``Registry``, ``Gates`` or ``Exports``."""
    if contract is Exports:
        # They are built on this file, so they are read only now.
        from nx_engine.modules.registry.exports import exporter
        from nx_engine.modules.registry.receive import receiver
        from nx_engine.modules.registry.transfer import Transfer

        return Transfer(exporter(), receiver())
    service = for_workspace()
    return service.gates if contract is Gates else service


def for_workspace() -> RegistryService:
    """The one service of the engine that runs now."""
    global _open
    engine = modules.current()
    with _lock:
        if _open is None or _open[0] is not engine:
            _open = (engine, _make())
        return _open[1]


def start() -> None:
    """The start of the engine calls this. ``registry.get(Gates)`` asks ``create()`` without
    saying which contract is wanted, so the gates are put in here (asked for on #1)."""
    global _stop_listening, _ticker
    service = for_workspace()
    modules.current().provide(Gates, service.gates)
    if host.current().mode == "server":
        _ticker = Ticker(service.tickets.tick, TICKET_SECONDS, name="tickets")
        service.tickets.wake = _ticker.wake
        _ticker.start()
    modules.get(Projects).register(service.stage)
    modules.get(Security).retention.register(
        WeightsKeeper(service, db.read_session, artifacts, line_names(modules.get(Projects)))
    )
    if modules.current().source("training") != "real":
        return
    _stop_listening = events.subscribe(RUN_FINISHED, _runs_finished)
    try:
        run_registrar().catch_up_everywhere()
    except Exception:  # the workspace opens all the same
        _log.exception("Runs that ended while the app was closed have no version yet")


def stop() -> None:
    global _stop_listening, _ticker
    if _ticker is not None:
        _ticker.close()
        _ticker = None
    if _stop_listening is not None:
        _stop_listening()
        _stop_listening = None


def _runs_finished(group: Sequence[events.Event]) -> None:
    """One run that fails here does not hold up the others. It is tried again at the next start."""
    for event in group:
        try:
            run_registrar().on_run_finished(event.data)
        except Exception:
            _log.exception("The run %s got no version", event.data.get("run_id"))


def _make() -> RegistryService:
    return RegistryService(
        session=db.session,
        read_session=db.read_session,
        projects=later(lambda: modules.get(Projects)),
        datasets=later(lambda: modules.get(Datasets)),
        sources=later(lambda: modules.get(Sources)),
        files=artifacts,
        audit=later(lambda: modules.get(Security).audit),
        evaluation=later(lambda: modules.get(Evaluation)),
        catalogue=later(lambda: modules.get(Catalogue)),
        cost=later(lambda: modules.get(Cost)),
        fit=later(lambda: modules.get(Fit)),
        distill=later(lambda: modules.get(Distill)),
        retention=later(lambda: modules.get(Security).retention),
        publish=_publish,
        secrets=later(lambda: modules.get(Security).secrets),
        identity=later(lambda: modules.get(Security).identity),
        egress=later(lambda: modules.get(Security).egress),
        is_team=lambda: host.current().mode == "server",
        as_the_app=lambda: jobs.as_caller(None),
        is_on_hold=jobs.on_hold,
    )


def run_registrar() -> RunRegistrar:
    """Turns ended training runs into versions."""
    return RunRegistrar(
        registry=for_workspace(),
        runs=modules.get(Training),
        projects=modules.get(Projects),
        catalogue=modules.get(Catalogue),
        datasets=modules.get(Datasets),
        files=artifacts,
    )


def _publish(topic: str, data: Mapping[str, object]) -> None:
    """Nothing depends on these messages. They only make a screen show a change earlier."""
    events.publish(topic, data)


class RegistryService:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        projects: Projects,
        datasets: Datasets,
        sources: Sources,
        files: FileStore,
        audit: Audit,
        evaluation: Evaluation,
        catalogue: Catalogue,
        cost: Cost,
        fit: Fit,
        distill: Distill,
        retention: Retention,
        publish: Publish,
        secrets: Secrets,
        identity: Identity,
        egress: Egress,
        is_team: Callable[[], bool] = lambda: False,
        as_the_app: Callable[[], AbstractContextManager[object]] = nullcontext,
        is_on_hold: Callable[[], bool] = lambda: False,
        clock: Clock = utc_now,
    ) -> None:
        self._session = session
        self._read = read_session
        self._projects = projects
        self._datasets = datasets
        self._files = files
        self._audit = audit
        self._retention = retention
        self._publish = publish
        self._clock = clock
        self.people = People(identity)
        self.stand_ins = StandIns(
            session=session,
            read_session=read_session,
            audit=audit,
            identity=identity,
            people=self.people,
            is_team=is_team,
            clock=clock,
        )
        self.approvers = Approvers(
            identity=identity, people=self.people, stand_ins=self.stand_ins, is_team=is_team
        )
        makers = Makers(audit, datasets)
        self.audience = Audience(datasets, self.get)
        self.lineage = Lineage(
            session=session,
            read_session=read_session,
            datasets=datasets,
            sources=sources,
            projects=projects,
            clock=clock,
        )
        self.signer = Signer(
            session=session,
            read_session=read_session,
            secrets=secrets,
            audit=audit,
            who=identity.current,
            load_version=lambda open_session, version_id: _version(_load(open_session, version_id)),
            clock=clock,
        )
        self.gates = GateService(
            session=session,
            read_session=read_session,
            audit=audit,
            publish=publish,
            approvers=self.approvers,
            makers=makers,
            clock=clock,
        )
        self.tickets = Tickets(
            session=session,
            read_session=read_session,
            gates=self.gates,
            identity=identity,
            people=self.people,
            audit=audit,
            secrets=secrets,
            egress=egress,
            publish=publish,
            clock=clock,
            is_team=is_team,
            as_the_app=as_the_app,
            is_on_hold=is_on_hold,
        )
        self.stage = ApproveStage(
            session=session,
            read_session=read_session,
            projects=projects,
            gates=self.gates,
            tickets=self.tickets,
            files=files,
            audit=audit,
            clock=clock,
        )
        self.releases = Releases(
            read_session=read_session,
            gates=self.gates,
            evaluation=evaluation,
            projects=projects,
            datasets=datasets,
            audience=self.audience,
            makers=makers,
            clock=clock,
        )
        self.gates.provide_owner(GateKind.PROMOTION, self.releases)
        self.gates.provide_makers(GateKind.PROMOTION, self.releases.made_by)
        self.packs = Packs(
            session=session,
            read_session=read_session,
            files=files,
            signer=self.signer,
            collector=Collector(
                read_session=read_session,
                load_version=self.get,
                lineage=self.lineage,
                gate_settings=self.gates.gate_settings,
                projects=projects,
                evaluation=evaluation,
                datasets=datasets,
                catalogue=catalogue,
                cost=cost,
                fit=fit,
                distill=distill,
            ),
            audit=audit,
            who=identity.current,
            clock=clock,
        )
        self.cards = Cards(
            session=session,
            read_session=read_session,
            load_version=self.get,
            lineage=self.lineage,
            projects=projects,
            datasets=datasets,
            audit=audit,
            who=identity.current,
            clock=clock,
        )
        self.card_templates = Templates(
            session=session,
            read_session=read_session,
            files=files,
            audit=audit,
            who=identity.current,
            clock=clock,
        )
        self.gates.provide_witness(GateKind.PROMOTION, self._keep_release)

    def _keep_release(self, request: GateRequest) -> StoreRecord:
        """A release keeps its evidence pack and its own copy of the cards."""
        keep_cards, texts = self.cards.witness(request)
        keep_pack = self.packs.witness(request, texts)

        def store(session: Session, decision: GateDecision) -> None:
            keep_pack(session, decision)
            keep_cards(session, decision)

        return store

    # Register

    def register(self, new: NewVersion) -> Version:
        line = self._projects.require_writable(new.line_id)
        check_new_version(new)
        content = _content_digest(new)
        for attempt in range(_ATTEMPTS):
            try:
                with self._session() as session:
                    row = session.scalar(select(VersionRow).where(VersionRow.run_id == new.run_id))
                    if row is not None:
                        return _same_run(row, content)
                    row = self._insert(session, new, line, content)
                    version = _version(row)
                break
            except IntegrityError:
                # Somebody registered the same run, or used the same number, just now.
                if attempt == _ATTEMPTS - 1:
                    raise
        self._hold_datasets(version)
        if new.origin is not VersionOrigin.IMPORT:
            self._sign_new(version)
        self._publish(TOPIC_VERSION_REGISTERED, version.as_dict())
        if version.health is Health.DAMAGED:
            self._publish(TOPIC_VERSION_DAMAGED, version.as_dict())
        return version

    def _hold_datasets(self, version: Version) -> None:
        """A dataset that a version was trained on cannot be deleted any more."""
        for dataset in version.datasets:
            try:
                self._datasets.record_use(
                    dataset.dataset_version_id,
                    user_kind="model_version",
                    user_id=version.id,
                    user_name=version.name,
                )
            except (DatasetsError, NotAvailableError) as error:
                _log.warning(
                    "The use of the dataset %s by %s was not noted: %s",
                    dataset.dataset_version_id,
                    version.id,
                    error.code,
                )

    def _sign_new(self, version: Version) -> None:
        """The version stays when it cannot be signed now, for example because the secret
        store is locked. Then it cannot be loaded until the user signs it."""
        try:
            why = "Signed after its run."
            if version.origin is VersionOrigin.BUILD:
                why = "Signed after it was made from a version with a valid signature."
            self.signer.sign_own(version.id, reason=why, actor=THE_APP)
        except RegistryError as error:
            _log.warning("%s was registered without a signature: %s", version.id, error.code)

    def _insert(
        self, session: Session, new: NewVersion, of_line: ModelLine, content: str
    ) -> VersionRow:
        parent = None
        if new.parent_version_id is not None:
            parent = _version(_load(session, new.parent_version_id))
        if new.origin is VersionOrigin.BUILD:
            check_build(new, parent)
        line = _lock_line(session, new.line_id)
        if line is None:
            line = LineRow(line_id=new.line_id, project_id=of_line.project_id, last_number=0)
            session.add(line)
        line.last_number += 1
        at = self._clock()
        row = VersionRow(
            id=new_id(),
            line_id=new.line_id,
            project_id=of_line.project_id,
            number=line.last_number,
            run_id=new.run_id,
            content_digest=content,
            origin=new.origin,
            base_model_id=new.base.model_id,
            base_name=new.base.name,
            base_revision=new.base.revision,
            base_digest=new.base.digest,
            base_licence=new.base.licence,
            method=new.method,
            owner_name=new.owner_name,
            status=VersionStatus.CANDIDATE,
            traffic_percent=0,
            revision=1,
            registered_at=at,
            status_changed_at=at,
            trained_at=new.trained_at,
            parent_version_id=new.parent_version_id,
            settings=dict(new.settings),
            teachers=[asdict(teacher) for teacher in new.teachers],
            precision=new.precision,
            note=new.note,
            health=Health.OK,
            files=[
                FileRow(
                    position=n, name=f.name, digest=f.digest, size_bytes=f.size_bytes, role=f.role
                )
                for n, f in enumerate(new.files)
            ],
            datasets=[
                DatasetLinkRow(
                    position=n,
                    dataset_version_id=d.dataset_version_id,
                    digest=d.digest,
                    role=d.role,
                )
                for n, d in enumerate(new.datasets)
            ],
        )
        session.add(row)
        session.flush()
        if missing := self._keep_files(row, of_line.name):
            row.health = Health.DAMAGED
            row.health_reason = _missing_reason(missing)
        self._record(
            session,
            "registry.version_registered",
            row,
            {
                "line_id": row.line_id,
                "number": row.number,
                "run_id": row.run_id,
                "origin": row.origin,
                "base_model_id": row.base_model_id,
                "file_count": len(row.files),
                "health": row.health,
            },
        )
        return row

    def _keep_files(self, row: VersionRow, line_name: str) -> list[str]:
        """Tells the file store that this version needs its files. Returns the names of files
        that are not there."""
        missing = []
        for file in row.files:
            try:
                if not self._files.exists(file.digest, project_id=row.project_id):
                    raise FileMissingError(file.digest)
                self._files.use(
                    file.digest,
                    "registry.version",
                    row.id,
                    label=f"{line_name}, v{row.number}",
                    file_name=file.name,
                    project_id=row.project_id,
                )
            except FileMissingError:
                missing.append(file.name)
        return missing

    # Read

    def get(self, version_id: str) -> Version:
        with self._read() as session:
            return _version(_load(session, version_id))

    def find_by_run(self, run_id: str) -> Version | None:
        with self._read() as session:
            row = session.scalar(select(VersionRow).where(VersionRow.run_id == run_id))
            return None if row is None else _version(row)

    def list_versions(
        self,
        line_id: str,
        *,
        statuses: Sequence[VersionStatus] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> VersionPage:
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be from 1 to {MAX_LIMIT}")
        query = select(VersionRow).where(VersionRow.line_id == line_id)
        if statuses:
            query = query.where(VersionRow.status.in_(list(statuses)))
        if cursor is not None:
            if not (cursor.isascii() and cursor.isdigit() and len(cursor) <= 9):
                raise InvalidCursorError("This place in the list is not valid.")
            query = query.where(VersionRow.number < int(cursor))
        with self._read() as session:
            rows = session.scalars(query.order_by(VersionRow.number.desc()).limit(limit + 1)).all()
            items = tuple(_version(row) for row in rows[:limit])
        return VersionPage(
            items=items, next_cursor=str(items[-1].number) if len(rows) > limit else None
        )

    def find_versions(
        self,
        page: PageRequest,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
        run_id: str | None = None,
        statuses: Sequence[VersionStatus] = (),
    ) -> Page[Version]:
        """The versions of all lines, newest first, for the screens."""
        query = select(VersionRow)
        if project_id is not None:
            query = query.where(VersionRow.project_id == project_id)
        if line_id is not None:
            query = query.where(VersionRow.line_id == line_id)
        if run_id is not None:
            query = query.where(VersionRow.run_id == run_id)
        if statuses:
            query = query.where(VersionRow.status.in_(list(statuses)))
        with self._read() as session:
            rows = db.paginate(session, query, page, key=VersionRow.id, newest_first=True)
            return Page(items=[_version(r) for r in rows.items], next_cursor=rows.next_cursor)

    def lines(self, project_id: str | None = None) -> Sequence[str]:
        """The model lines that have a version."""
        query = select(LineRow.line_id).order_by(LineRow.line_id)
        if project_id is not None:
            query = query.where(LineRow.project_id == project_id)
        with self._read() as session:
            return session.scalars(query).all()

    def project_of(self, line_id: str) -> str:
        """The project whose files the versions of this line are."""
        with self._read() as session:
            line = session.get(LineRow, line_id)
            if line is not None:
                return line.project_id
        return self._projects.get_line(line_id).project_id

    def live(self, line_id: str) -> Version | None:
        with self._read() as session:
            row = _in_status(session, line_id, VersionStatus.LIVE)
            return None if row is None else _version(row)

    def rollback_target(self, line_id: str) -> Version | None:
        with self._read() as session:
            row = session.scalar(
                select(VersionRow)
                .where(
                    VersionRow.line_id == line_id,
                    VersionRow.status == VersionStatus.ROLLBACK_TARGET,
                    VersionRow.health == Health.OK,
                    VersionRow.held_since.is_(None),
                )
                .order_by(VersionRow.status_changed_at.desc(), VersionRow.number.desc())
                .limit(1)
            )
            return None if row is None else _version(row)

    def history(self, version_id: str) -> tuple[StatusChange, ...]:
        """Every change of state of one version, oldest first."""
        with self._read() as session:
            _load(session, version_id)
            rows = session.scalars(
                select(StatusChangeRow)
                .where(StatusChangeRow.version_id == version_id)
                .order_by(StatusChangeRow.id)
            )
            return tuple(_change(row) for row in rows)

    # Change

    def add_scores(self, version_id: str, scores: Sequence[Score]) -> Version:
        with self._session() as session:
            row = _load(session, version_id, lock=True)
            for score in scores:
                key = _score_key(score)
                old = next((s for s in row.scores if _score_key(_score(s)) == key), None)
                if old is not None:
                    row.scores.remove(old)
                row.scores.append(
                    ScoreRow(
                        evaluation_id=score.evaluation_id,
                        test_set_version_id=score.test_set_version_id,
                        against=score.against,
                        slice_name=score.slice_name,
                        value=score.value,
                        low=score.low,
                        high=score.high,
                        cases=score.cases,
                        measured_at=score.measured_at,
                    )
                )
            row.revision += 1
            session.flush()
            self._record(
                session,
                "registry.scores_added",
                row,
                {
                    "score_count": len(scores),
                    "evaluation_id": _one([s.evaluation_id for s in scores]),
                },
                category=AuditCategory.TEST,
            )
            return _version(row)

    def set_status(
        self,
        version_id: str,
        status: VersionStatus,
        *,
        reason: str,
        actor: Actor | None = None,
        traffic_percent: int | None = None,
        replaces: str | None = None,
        expected_revision: int | None = None,
    ) -> StatusChange:
        reason = reason.strip()
        if not reason:
            raise StatusChangeRefusedError(
                "A change of state needs a reason.", next_step="Write one sentence that says why."
            )
        who = actor or self.approvers.current()
        needs_release = status in TAKES_TRAFFIC or status is VersionStatus.SHADOW
        problems: tuple[GateProblem, ...] = ()
        if needs_release:
            # Other modules answer this, so no session is open here.
            version = self.get(version_id)
            if (practice := self._practice(version)) is not None:
                raise StatusChangeRefusedError(practice, next_step=_PRACTICE_NEXT_STEP)
            self.audience.require(version)
            problems = self.releases.problems(version_id)
            self.releases.note_when_off(version_id)
        try:
            with self._session() as session:
                row = _load(session, version_id, lock=True)
                if expected_revision is not None and expected_revision != row.revision:
                    raise StatusConflictError(
                        f"v{row.number} was changed in the meantime. It is now in the state "
                        f"“{row.status.replace('_', ' ')}”."
                    )
                share = _new_share(row, status, traffic_percent)
                if needs_release:
                    self._require_servable(session, row, problems)
                changes = self._apply(session, row, status, share, replaces, who, reason)
        except IntegrityError as error:
            raise StatusConflictError(
                "Another change in this model line was faster, so nothing was changed."
            ) from error
        for change in changes:
            self._publish(TOPIC_STATUS_CHANGED, change.as_dict())
        return next(c for c in changes if c.version_id == version_id)

    def _apply(
        self,
        session: Session,
        row: VersionRow,
        status: VersionStatus,
        share: int,
        replaces: str | None,
        actor: Actor,
        reason: str,
    ) -> list[StatusChange]:
        live = _in_status(session, row.line_id, VersionStatus.LIVE)
        canary = _in_status(session, row.line_id, VersionStatus.CANARY)
        changes: list[StatusChange] = []

        def write(target: VersionRow, after: VersionStatus, percent: int, why: str) -> None:
            changes.append(self._write(session, target, after, percent, actor, why))

        if status is VersionStatus.CANARY and canary is not None and canary is not row:
            raise StatusConflictError(
                f"v{canary.number} is already the canary of this line, with "
                f"{canary.traffic_percent}% of the traffic.",
                next_step="Finish or stop that rollout first.",
            )
        if status is VersionStatus.LIVE:
            if live is not None and replaces != live.id:
                raise StatusConflictError(
                    f"v{live.number} is live in this line. Only one version can be live.",
                    next_step=f"Look at v{live.number}, then say that this version replaces it.",
                )
            if live is None and replaces is not None:
                raise StatusConflictError("The version to be replaced is not live any more.")
            if live is not None:
                step_back = row.status == VersionStatus.ROLLBACK_TARGET
                after = VersionStatus.CANDIDATE if step_back else VersionStatus.ROLLBACK_TARGET
                write(live, after, 0, f"Replaced by v{row.number}. {reason}")
            share = 100 - (
                canary.traffic_percent if canary is not None and canary is not row else 0
            )
        write(row, status, share, reason)

        # The live version takes what the canary leaves.
        live = _in_status(session, row.line_id, VersionStatus.LIVE)
        canary = _in_status(session, row.line_id, VersionStatus.CANARY)
        if live is not None:
            rest = 100 - (canary.traffic_percent if canary is not None else 0)
            if rest != live.traffic_percent:
                write(live, VersionStatus.LIVE, rest, reason)
        return changes

    def _write(
        self,
        session: Session,
        row: VersionRow,
        status: VersionStatus,
        share: int,
        actor: Actor,
        reason: str,
    ) -> StatusChange:
        change = StatusChange(
            version_id=row.id,
            line_id=row.line_id,
            before=VersionStatus(row.status),
            after=status,
            traffic_before=row.traffic_percent,
            traffic_after=share,
            actor=actor,
            reason=reason,
            at=self._clock(),
        )
        row.status = status
        row.traffic_percent = share
        row.revision += 1
        row.status_changed_at = change.at
        session.add(
            StatusChangeRow(
                version_id=change.version_id,
                line_id=change.line_id,
                before=change.before,
                after=change.after,
                traffic_before=change.traffic_before,
                traffic_after=change.traffic_after,
                actor_kind=actor.kind,
                actor_name=actor.name,
                actor_id=actor.id,
                reason=reason,
                at=change.at,
            )
        )
        if status in (VersionStatus.CANDIDATE, VersionStatus.RETIRED):
            self.releases.end(session, row, f"It became a {status.value} version. {reason}", actor)
            _keep_hold(row, None)  # It needs a new decision now, and that one is enough.
        # The old live version has to be out of the way before the new one is written.
        session.flush()
        self._record(
            session,
            "registry.status_changed",
            row,
            {
                "line_id": row.line_id,
                "number": row.number,
                "before": change.before.value,
                "after": change.after.value,
                "traffic_before": change.traffic_before,
                "traffic_after": change.traffic_after,
                "reason": one_line(reason),
            },
            category=AuditCategory.DEPLOYMENT,
            actor=actor,
        )
        return change

    # Lineage

    def trace(
        self,
        id: str,
        direction: Direction,
        *,
        kind: NodeKind | None = None,
        only: Sequence[NodeKind] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Trace:
        return self.lineage.trace(id, direction, kind=kind, only=only, cursor=cursor, limit=limit)

    def check_links(self) -> LinkReport:
        return self.lineage.check_links()

    # Serve

    def hold_back(self, version_id: str, *, reason: str, actor: Actor | None = None) -> Version:
        who = actor or self.approvers.current()
        return self._change_hold(
            version_id, Hold(since=self._clock(), reason=_needed(reason), by=who), reason, who
        )

    def let_answer(self, version_id: str, *, reason: str, actor: Actor | None = None) -> Version:
        """On the team server not by somebody who built it (REG-5)."""
        self.check_not_own_work(version_id)
        who = actor or self.approvers.current()
        return self._change_hold(version_id, None, _needed(reason), who)

    def check_not_own_work(self, version_id: str) -> None:
        """For a step without a gate that lets a version be used."""
        version = self.get(version_id)
        self.approvers.check_not_own(version.project_id, self.releases.who_made(version_id))

    def _change_hold(
        self, version_id: str, hold: Hold | None, reason: str, actor: Actor
    ) -> Version:
        with self._session() as session:
            row = _load(session, version_id, lock=True)
            if (row.held_since is None) is (hold is None):
                return _version(row)
            _keep_hold(row, hold)
            row.revision += 1
            session.flush()
            self._record(
                session,
                "registry.version_held_back" if hold else "registry.version_let_answer",
                row,
                {
                    "line_id": row.line_id,
                    "number": row.number,
                    "status": row.status,
                    "reason": one_line(reason),
                },
                category=AuditCategory.DEPLOYMENT,
                actor=actor,
            )
            version = _version(row)
        self._publish(TOPIC_HOLD_CHANGED, version.as_dict())
        return version

    def _practice(self, version: Version) -> str | None:
        """Why a version of the practice project never answers real users."""
        if not practice_projects(self._projects)(version.project_id):
            return None
        return f"{version.name} is from the practice project. It has learnt from made-up data."

    def can_serve(self, version_id: str) -> ServeCheck:
        version = self.get(version_id)
        if (practice := self._practice(version)) is not None:
            return ServeCheck(
                version_id=version_id,
                allowed=False,
                reasons=(practice,),
                next_step=_PRACTICE_NEXT_STEP,
            )
        problems = self.releases.problems(version_id)
        audience = self.audience.before_the_first_answer(version)
        with self._read() as session:
            row = _load(session, version_id)
            reasons = []
            next_step = None
            unusable = why_unusable(f"v{row.number}", Health(row.health), row.health_reason)
            if unusable is not None:
                reasons.append(unusable.detail)
            elif not self.signer.is_signed(session, version_id):
                reasons.append(f"v{row.number} has no signature, so it cannot be loaded.")
                next_step = SignatureMissingError.next_step
            if (hold := _hold(row)) is not None:
                reasons.append(explain_hold(f"v{row.number}", hold))
                next_step = next_step or VersionHeldError.next_step
            not_released = self.releases.reasons(session, row, problems)
            if unusable is not None:
                next_step = unusable.next_step
            elif not_released:
                next_step = NotReleasedError.next_step
            return ServeCheck(
                version_id=version_id,
                allowed=not reasons and not not_released and audience.allowed,
                reasons=(*reasons, *not_released, *audience.reasons),
                next_step=next_step or audience.next_step,
            )

    def check_audience(self, version_id: str) -> ServeCheck:
        return self.audience.check(version_id)

    def ask_release(self, version_id: str) -> Gate:
        """Open the promotion gate of a version. The answer lets it answer real users."""
        with self._read() as session:
            self._require_loadable(session, _load(session, version_id))
        return self.releases.ask(version_id)

    def release_by_rule(self, version_id: str, *, allowed_by: Actor, reason: str) -> GateDecision:
        with self._read() as session:
            self._require_loadable(session, _load(session, version_id))
        return self.releases.by_rule(version_id, allowed_by, reason)

    def _require_loadable(self, session: Session, row: VersionRow) -> None:
        unusable = why_unusable(f"v{row.number}", Health(row.health), row.health_reason)
        if unusable is not None:
            raise unusable
        if not self.signer.is_signed(session, row.id):
            raise SignatureMissingError(f"v{row.number} has no signature, so it cannot be loaded.")

    def _require_servable(
        self, session: Session, row: VersionRow, problems: Sequence[GateProblem]
    ) -> None:
        self._require_loadable(session, row)
        if (hold := _hold(row)) is not None:
            raise VersionHeldError(explain_hold(f"v{row.number}", hold))
        reasons = self.releases.reasons(session, row, problems)
        if reasons:
            raise NotReleasedError(" ".join(reasons))

    def check_load(
        self,
        version_id: str,
        purpose: LoadPurpose,
        *,
        base_digest: str | None = None,
    ) -> LoadPermit:
        try:
            return self._check_load(version_id, purpose, base_digest)
        except (LoadRefusedError, NotReleasedError, VersionDamagedError) as error:
            self._note_refusal(version_id, purpose, error)
            raise

    def _check_load(
        self, version_id: str, purpose: LoadPurpose, base_digest: str | None
    ) -> LoadPermit:
        version = self.get(version_id)
        unusable = why_unusable(version.name, version.health, version.health_reason)
        if unusable is not None:
            raise unusable
        if version.is_adapter and base_digest != version.base.digest:
            found = "No base model was named." if base_digest is None else "This is another one."
            raise BaseModelMismatchError(
                f"{version.name} was trained on {version.base.name}, revision "
                f"{version.base.revision}. {found}"
            )
        signature = self.signer.check(version)
        if purpose is LoadPurpose.PRODUCTION:
            if (practice := self._practice(version)) is not None:
                raise NotReleasedError(practice, next_step=_PRACTICE_NEXT_STEP)
            self.audience.require(version)
            problems = self.releases.problems(version_id)
            with self._read() as session:
                self._require_servable(session, _load(session, version_id), problems)
        # Last, because it reads every byte. Nothing is trusted because it was fine before.
        checked = self.check_files(version_id)
        if checked.health is Health.DAMAGED:
            raise FileChangedError(f"{version.name} is not loaded. {checked.health_reason}")
        return LoadPermit(
            version_id=version_id,
            purpose=purpose,
            base=version.base,
            files=version.files,
            signed_by=signature.signed_by,
            key_id=signature.key_id,
            checked_at=self._clock(),
        )

    def _note_refusal(self, version_id: str, purpose: LoadPurpose, error: RegistryError) -> None:
        try:
            self._audit.record(
                "registry.load_refused",
                "model_version",
                version_id,
                {"purpose": purpose.value, "code": error.code},
                category=AuditCategory.SECURITY,
                result=AuditResult.REFUSED,
            )
        except SecurityError:
            # The answer is no either way, so a full log must not hide it.
            _log.exception("The refusal could not be written to the activity log.")

    def check_files(self, version_id: str) -> Version:
        before = self.get(version_id)
        if before.health is Health.DELETED:
            return before
        states = {
            f.name: self._files.check(f.digest, project_id=before.project_id) for f in before.files
        }
        reason = _damage_reason(states)
        with self._session() as session:
            row = _load(session, version_id, lock=True)
            health = Health.DAMAGED if reason else Health.OK
            if row.health == Health.DELETED:  # just now
                return _version(row)
            changed = (row.health, row.health_reason) != (health, reason)
            if changed:
                row.health = health
                row.health_reason = reason
                row.revision += 1
                session.flush()
                self._record(
                    session,
                    "registry.version_damaged" if reason else "registry.version_repaired",
                    row,
                    {"number": row.number, "reason": one_line(reason or "")},
                )
            version = _version(row)
        if changed and reason:
            self._publish(TOPIC_VERSION_DAMAGED, version.as_dict())
        return version

    def delete_files(
        self,
        version_id: str,
        *,
        reason: str,
        actor: Actor | None = None,
        although_in_use: bool = False,
    ) -> Version:
        who, reason = actor or self.approvers.current(), _needed(reason)
        version = self.get(version_id)
        self._retention.refuse_held(project_id=version.project_id, object_id=version_id)
        if although_in_use and version.status in _IN_USE:
            self.hold_back(version_id, reason=reason, actor=who)
        with self._session() as session:
            row = _load(session, version_id, lock=True)
            if row.health != Health.DELETED:
                if not although_in_use and (use := _IN_USE.get(VersionStatus(row.status))):
                    line = self._projects.get_line(row.line_id).name
                    raise VersionInUseError(f"v{row.number} of “{line}” {use}.")
                row.health, row.health_reason = Health.DELETED, reason
                row.revision += 1
                session.flush()
                self._record(
                    session,
                    "registry.files_deleted",
                    row,
                    {"number": row.number, "files": len(row.files), "reason": one_line(reason)},
                    actor=who,
                )
            version = _version(row)
        # Only now, because a file does not come back when the step above is taken back.
        self._files.release("registry.version", version_id)
        digests = list(dict.fromkeys(file.digest for file in version.files))
        for digest in digests:
            if not self._files.users(digest, project_id=version.project_id):
                self._files.delete(digest, project_id=version.project_id)
        self._publish(
            TOPIC_FILES_DELETED,
            version.as_dict() | {"run_id": version.run_id, "digests": digests},
        )
        return version

    def _record(
        self,
        session: Session,
        action: str,
        row: VersionRow,
        details: Details,
        *,
        category: AuditCategory = AuditCategory.CHANGE,
        actor: Actor | None = None,
    ) -> None:
        """Saved together with the change. When the log refuses, nothing is changed."""
        self._audit.record(
            action,
            "model_version",
            row.id,
            details,
            category=category,
            project_id=row.project_id,
            actor=actor,
            session=session,
        )


# Checks


def check_new_version(new: NewVersion) -> None:
    """Raises InvalidVersionError with the name of the wrong field."""
    if not new.run_id.strip():
        raise InvalidVersionError("The field “run_id” is empty.")
    if not new.owner_name.strip():
        raise InvalidVersionError("The field “owner_name” is empty. Every version needs an owner.")
    if not new.files:
        raise InvalidVersionError("The field “files” is empty. A version needs its files.")
    if not any(f.role in (FileRole.ADAPTER, FileRole.WEIGHTS) for f in new.files):
        raise InvalidVersionError("The field “files” has neither an adapter nor weights.")
    if new.base.revision.strip().lower() in _MOVING_REVISIONS:
        raise InvalidVersionError(
            f"The field “base.revision” is “{new.base.revision}”, which can change. "
            "Name the exact commit."
        )
    names = set()
    for file in new.files:
        if not is_plain_path(file.name) or file.name.casefold() in names:
            raise InvalidVersionError(
                f"The file name “{file.name}” is not allowed, or is there twice."
            )
        names.add(file.name.casefold())
        if file.name.lower().endswith(_UNSAFE_FILE_TYPES):
            raise InvalidVersionError(
                f"The file “{file.name}” has a type that can run code when it is opened. "
                "Only safetensors are allowed."
            )
        if file.role in (FileRole.ADAPTER, FileRole.WEIGHTS) and not file.name.endswith(
            ".safetensors"
        ):
            raise InvalidVersionError(f"The weights “{file.name}” are not a safetensors file.")
        if file.size_bytes < 0:
            raise InvalidVersionError(f"The size of “{file.name}” is less than zero.")
    digests = [("base.digest", new.base.digest)]
    digests += [(f"files, {f.name}", f.digest) for f in new.files]
    digests += [(f"datasets, {d.dataset_version_id}", d.digest) for d in new.datasets]
    for field, digest in digests:
        if not _DIGEST.fullmatch(digest):
            raise InvalidVersionError(f"The digest in “{field}” is not a SHA-256 in small letters.")
    if not new.datasets and new.origin not in (VersionOrigin.IMPORT, VersionOrigin.BUILD):
        raise InvalidVersionError(
            "The field “datasets” is empty. A run has at least one dataset version."
        )
    if new.origin is VersionOrigin.FAILED_RUN and not (new.note or "").strip():
        raise InvalidVersionError(
            "The field “note” is empty. Say why the checkpoint of a failed run is worth keeping."
        )


def _same_run(row: VersionRow, content: str) -> Version:
    if row.content_digest != content:
        raise RunAlreadyRegisteredError(
            f"The run {row.run_id} is already registered as v{row.number}, with different content."
        )
    return _version(row)


def _new_share(row: VersionRow, status: VersionStatus, wanted: int | None) -> int:
    """Check the change against the table of states, and return the new share."""
    current = VersionStatus(row.status)
    if status is VersionStatus.CANARY:
        if wanted is None or not 1 <= wanted <= 99:
            raise StatusChangeRefusedError(
                "A canary needs a share of the traffic from 1 to 99 percent.",
                next_step="Choose a share, for example 10.",
            )
        if current is VersionStatus.CANARY and wanted != row.traffic_percent:
            return wanted
    refusal = explain_refusal(current, status)
    if refusal is not None:
        raise StatusChangeRefusedError(f"v{row.number}: {refusal[0]}", next_step=refusal[1])
    return wanted or 0 if status is VersionStatus.CANARY else 0


def _missing_reason(names: Sequence[str]) -> str:
    return _damage_reason(dict.fromkeys(names, FileState.MISSING)) or ""


def _damage_reason(states: dict[str, FileState]) -> str | None:
    parts = []
    for state, words in ((FileState.MISSING, "missing"), (FileState.CHANGED, "changed")):
        names = [name for name, found in states.items() if found is state]
        if names:
            shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if names[3:] else "")
            parts.append(f"{shown} {'is' if len(names) == 1 else 'are'} {words}.")
    return " ".join(parts) or None


# Rows


def _lock_line(session: Session, line_id: str) -> LineRow | None:
    return session.scalar(select(LineRow).where(LineRow.line_id == line_id).with_for_update())


def _load(session: Session, version_id: str, *, lock: bool = False) -> VersionRow:
    row = session.get(VersionRow, version_id)
    if row is None:
        raise VersionNotFoundError(f"There is no model version with the ID {version_id}.")
    if lock:
        _lock_line(session, row.line_id)
        session.refresh(row)
    return row


def _in_status(session: Session, line_id: str, status: VersionStatus) -> VersionRow | None:
    return session.scalar(
        select(VersionRow).where(VersionRow.line_id == line_id, VersionRow.status == status)
    )


def _version(row: VersionRow) -> Version:
    return Version(
        id=row.id,
        line_id=row.line_id,
        project_id=row.project_id,
        number=row.number,
        run_id=row.run_id,
        origin=VersionOrigin(row.origin),
        base=BaseModel(
            model_id=row.base_model_id,
            name=row.base_name,
            revision=row.base_revision,
            digest=row.base_digest,
            licence=row.base_licence,
        ),
        method=Method(row.method),
        datasets=tuple(
            DatasetRef(
                dataset_version_id=d.dataset_version_id, digest=d.digest, role=DatasetRole(d.role)
            )
            for d in row.datasets
        ),
        teachers=tuple(TeacherRef(**teacher) for teacher in row.teachers),
        files=tuple(
            VersionFile(
                name=f.name, digest=f.digest, size_bytes=f.size_bytes, role=FileRole(f.role)
            )
            for f in row.files
        ),
        owner_name=row.owner_name,
        status=VersionStatus(row.status),
        traffic_percent=row.traffic_percent,
        revision=row.revision,
        registered_at=row.registered_at,
        status_changed_at=row.status_changed_at,
        scores=tuple(_score(s) for s in row.scores),
        parent_version_id=row.parent_version_id,
        settings=row.settings,
        precision=row.precision,
        trained_at=row.trained_at,
        note=row.note,
        health=Health(row.health),
        health_reason=row.health_reason,
        held=_hold(row),
    )


def _hold(row: VersionRow) -> Hold | None:
    if row.held_since is None:
        return None
    return Hold(
        since=row.held_since,
        reason=row.held_reason or "",
        by=Actor(
            kind=ActorKind(row.held_by_kind or ActorKind.SYSTEM),
            name=row.held_by_name or "",
            id=row.held_by_id or "",
        ),
    )


def _keep_hold(row: VersionRow, hold: Hold | None) -> None:
    row.held_since = hold.since if hold else None
    row.held_reason = hold.reason if hold else None
    row.held_by_kind = hold.by.kind if hold else None
    row.held_by_name = hold.by.name if hold else None
    row.held_by_id = hold.by.id if hold else None


def _needed(reason: str) -> str:
    if not reason.strip():
        raise StatusChangeRefusedError(
            "Holding a version back, or letting it answer again, needs a reason.",
            next_step="Write one sentence that says why.",
        )
    return reason.strip()


def _score(row: ScoreRow) -> Score:
    return Score(
        evaluation_id=row.evaluation_id,
        test_set_version_id=row.test_set_version_id,
        against=ScoreAgainst(row.against),
        value=row.value,
        low=row.low,
        high=row.high,
        cases=row.cases,
        measured_at=row.measured_at,
        slice_name=row.slice_name,
    )


def _score_key(score: Score) -> tuple[str, str, ScoreAgainst, str | None]:
    return score.evaluation_id, score.test_set_version_id, score.against, score.slice_name


def _change(row: StatusChangeRow) -> StatusChange:
    return StatusChange(
        version_id=row.version_id,
        line_id=row.line_id,
        before=VersionStatus(row.before),
        after=VersionStatus(row.after),
        traffic_before=row.traffic_before,
        traffic_after=row.traffic_after,
        actor=Actor(kind=ActorKind(row.actor_kind), name=row.actor_name, id=row.actor_id),
        reason=row.reason,
        at=row.at,
    )


def _content_digest(new: NewVersion) -> str:
    """What makes two registrations of one run the same."""
    content: dict[str, object] = {
        "line": new.line_id,
        "base": new.base.digest,
        "method": new.method.value,
        "datasets": sorted((d.dataset_version_id, d.digest, d.role.value) for d in new.datasets),
        "files": sorted((f.name, f.digest) for f in new.files),
    }
    if new.origin is VersionOrigin.BUILD:  # only these say what is new about it
        content |= {"original": new.parent_version_id, "settings": dict(new.settings)}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _one(values: Sequence[str]) -> str | None:
    return values[0] if len(set(values)) == 1 else None
